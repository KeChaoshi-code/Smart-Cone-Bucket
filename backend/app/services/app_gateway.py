"""App adapter: no fake users, GPS, devices, media, task progress or risks."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
from uuid import uuid4

from geoalchemy2 import Geography
from sqlalchemy import cast, func, or_, select
import jwt

from app.core.errors import APIError
from app.core.accounts import account_type, require_account_client
from app.core.security import create_access_token, access_token_claims, signing_key, verify_password
from app.models import AppRecord, AppSession, Alarm, Device, DeviceBinding, DeviceStatus, Event, GatewayCommand, GatewayDevice, GatewayMedia, User
from app.services import gateway
from app.services import app_contract as contract
from app.services.audit import record, set_actor
from app.services.app_routes import fixed_distance_steps
from app.services.bindings import bind_device, unbind_device
from app.services.events import create_event
from app.services.serializers import point_json, public_event
from app.schemas.api import EventCreate
from app.schemas.gateway import Command, route_budget, Step, resolve_device_code
from app.realtime.hub import hub


def issue_session(db, user, session=None):
    require_account_client(user, 'app')
    refresh = secrets.token_urlsafe(48)
    digest = hashlib.sha256(refresh.encode()).hexdigest()
    if session is None:
        session = AppSession(id=uuid4().hex, user_id=user.id, refresh_hash=digest, revoked=False,
                             expires_at=gateway.utc() + timedelta(days=7))
        db.add(session)
    else:
        session.refresh_hash = digest
    access = create_access_token(user.id, client_type='app')
    claims = access_token_claims(access)
    claims['app_session'] = session.id
    access = jwt.encode(claims, signing_key(), algorithm='HS256')
    record(db, 'app_login', 'auth', user.id)
    db.commit()
    return dict(token=access, access_token=access, token_type='bearer', expires_in=3600, expiresIn=3600,
                refresh_token=refresh, refreshToken=refresh,
                user=contract.profile(user))


def refresh_session(db, token):
    if not isinstance(token, str) or not 1 <= len(token) <= 256:
        gateway.fault('invalid_refresh_token', '刷新凭证无效', 401)
    session = db.scalar(select(AppSession).where(AppSession.refresh_hash == hashlib.sha256(token.encode()).hexdigest()).with_for_update())
    if session is None or session.revoked or session.expires_at <= gateway.utc():
        gateway.fault('invalid_refresh_token', '刷新凭证无效或已过期', 401)
    user = db.get(User, session.user_id)
    if user is None or not user.enabled:
        gateway.fault('invalid_refresh_token', '用户不可用', 401)
    return issue_session(db, user, session)


def authenticate_claims(db, claims):
    if claims.get('client_type') != 'app':
        gateway.fault('app_token_required', '请通过 App 接口登录', 401)
    user = db.get(User, int(claims['sub']))
    if user is None or not user.enabled:
        gateway.fault('invalid_token', '用户不可用', 401)
    require_account_client(user, 'app')
    sid = claims.get('app_session')
    if sid:
        session = db.get(AppSession, sid)
        if session is None or session.user_id != user.id or session.revoked or session.expires_at <= gateway.utc():
            gateway.fault('invalid_token', 'App 会话已退出或过期', 401)
    set_actor(db, 'web', user.id)
    return user


def device_list(db, user):
    devices = db.scalars(select(Device).join(DeviceBinding).where(DeviceBinding.user_id == user.id,
                DeviceBinding.binding_status == 'active', Device.enabled.is_(True)).order_by(Device.id))
    return [device_info(db, device) for device in devices]


def device_info(db, device):
    from app.services.binding_secrets import reveal
    from app.services.app_positions import current_position
    status = db.get(DeviceStatus, device.id)
    state = db.get(GatewayDevice, device.id)
    raw = state.status if state else {}
    binding = db.scalar(select(DeviceBinding).where(DeviceBinding.device_id == device.id, DeviceBinding.binding_status == 'active'))
    fresh = bool(state and gateway.online(state) and state.server_session == gateway.SERVER_SESSION)
    pairing_code = reveal(device)
    return dict(id=device.device_code, deviceId=device.device_code, device_code=device.device_code,
                name=device.name, type=device.device_type, device_type=device.device_type,
                binding_code=pairing_code, binding_code_configured=bool(device.binding_code_hash),
                binding_code_available=pairing_code is not None, set_id=None, master_code=None,
                deviceType='triangle' if device.device_type == 'triangle' else 'cone',
                role={'master_cone': 'master', 'slave_cone': 'slave'}.get(device.device_type),
                fw=raw.get('fw') or raw.get('firmware_version'), sn=raw.get('sn'),
                bound=bool(binding), boundAt=contract.milliseconds(binding.created_at) if binding else 0,
                lastSeenAt=contract.milliseconds(state.last_seen_at) if state else 0,
                online=fresh, started=raw.get('armed') is True, available=bool(device.enabled and fresh),
                batteryPercent=round(status.battery) if status and status.battery is not None else None,
                capabilities=dict(gps=raw.get('gps_capable') is True or isinstance(raw.get('location'), dict),
                                  cooperation=device.device_type == 'master_cone' and raw.get('cooperation_capable') is True,
                                  pause=raw.get('pause_capable') is True, eventReplay=raw.get('event_replay_capable') is True,
                                  camera=raw.get('video_capable') is True, battery=bool(status and status.battery is not None),
                                  tilt=raw.get('tilt_capable') is True, obstacle=raw.get('obstacle_capable') is True),
                battery=status.battery if status else None, enabled=device.enabled,
                position=current_position(db, status),
                videoUrl=f'/api/v1/device/video/stream?device_code={device.device_code}')


def bind(db, user, data):
    if (data.username is not None or data.password is not None) and (data.username != user.username or not data.password or not verify_password(data.password, user.password_hash)):
        gateway.fault('identity_mismatch', '账号密码与登录身份不一致', 401)
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    device = gateway.device_by_code(db, data.device_code, lock=True)
    if device.device_type == 'slave_cone':
        gateway.fault('slave_managed_by_master', '从桶通过已绑定主桶的成员关系管理，请先绑定主桶', 409)
    current = db.scalar(select(DeviceBinding).where(DeviceBinding.device_id == device.id, DeviceBinding.binding_status == 'active'))
    if current and current.user_id == user.id:
        # A verified owner may resync a manual/previous binding without creating
        # another relationship or presenting the pairing code again.
        binding = current
    else:
        requested_type = getattr(data, 'device_type', None)
        legacy_default = requested_type == 'triangle' and device.device_type == 'master_cone'
        if requested_type is not None and requested_type != device.device_type and not legacy_default:
            gateway.fault('device_type_mismatch', '设备类型与登记信息不一致')
        if not device.binding_code_hash:
            gateway.fault('binding_code_not_configured', '设备尚未配置绑定码，请先设置设备绑定码后由 App 自动绑定')
        try:
            binding, device = bind_device(db, user, data)
        except APIError as error:
            if error.code == 'INVALID_BINDING_CODE':
                gateway.fault('invalid_binding_code', '绑定码无效')
            if error.code in {'DEVICE_ALREADY_BOUND', 'USER_ALREADY_BOUND'}:
                gateway.fault('already_bound', '设备或用户已有绑定', 409)
            raise
        hub.close_user(user.id)
    if not device.binding_code_ciphertext and verify_password(data.binding_code, device.binding_code_hash or ''):
        from app.services.binding_secrets import remember
        remember(device, data.binding_code)
        db.commit()
    return dict(bindingId=binding.id, binding_id=binding.id, device=device_info(db, device),
                device_code=device.device_code, deviceId=device.device_code, status='bound')


def latest_task(db, device_id):
    return db.scalar(select(GatewayCommand).where(GatewayCommand.device_id == device_id,
        ~GatewayCommand.payload.has_key('_embedded_parent'),
        or_(GatewayCommand.payload['target_device_code'].astext.is_(None),
            GatewayCommand.payload['target_device_code'].astext==select(Device.device_code).where(Device.id==device_id).scalar_subquery()),
        or_(GatewayCommand.action.in_(['deploy','distance_deploy']),
            (GatewayCommand.action == 'arm') & GatewayCommand.payload['_app'].has_key('next_steps'),
            GatewayCommand.payload['_app']['manual_task'].as_boolean().is_(True)))
        .order_by(GatewayCommand.created_at.desc(), GatewayCommand.seq.desc()).limit(1))


def device_status(db, user, code):
    device = gateway.owned_device(db, user, code)
    snap = gateway.status_snapshot(db, device)
    raw = snap['status'] or {}
    hardware = db.get(DeviceStatus, device.id)
    deployment = raw.get('deployment_id')
    task = latest_task(db, device.id)
    task_info = dict(state='idle', source='app', targetM=0, traveledM=0, heading=0, segments=[])
    if task:
        meta = task.payload.get('_app', {})
        total = raw.get('deployment_total') if deployment == task.id else len(task.payload.get('steps', []))
        step = raw.get('deployment_step', 0) if deployment == task.id else 0
        total = total if type(total) is int and total >= 0 else 0
        step = step if type(step) is int and step >= 0 else 0
        awaiting = task.status == 'completed' and bool(meta.get('remaining_segments')) and not meta.get('cancelled')
        command_status = gateway.effective_command_status(task)
        app_status = 'awaiting_confirm' if awaiting else {'queued': 'pending', 'accepted': 'running', 'completed': 'done', 'rejected': 'failed', 'stopped': 'cancelled', 'expired': 'failed', 'cancelled': 'cancelled'}.get(command_status, command_status)
        if task.action == 'arm' and app_status in {'running', 'done'}:
            app_status = 'pending'
        if meta.get('cancelled'):
            app_status = 'cancelled'
        elif meta.get('manual_task'):
            app_status = 'failed' if command_status in ('expired', 'rejected') else 'running'
        completed_steps = total if task.status == 'completed' else max(0, step - 1)
        task_info = dict(id=meta.get('id', task.id), commandId=task.id, status=app_status, commandStatus=command_status,
                         lane=meta.get('lane'), kind=meta.get('kind'), step=step, total=total,
                         segmentIndex=meta.get('segment_index'), segmentTotal=meta.get('segment_total'),
                         progress=min(1, completed_steps / total) if total and deployment == task.id else None)
        task_info.update(state={'pending': 'running', 'awaiting_confirm': 'running', 'cancelled': 'canceled'}.get(app_status, app_status),
                         source='app', targetM=meta.get('targetM', 0), traveledM=0, heading=0,
                         resultNote=None, segments=[])
        source_segments = meta.get('segments', [])
        spans = meta.get('segment_spans', [])
        segment_index = meta.get('segment_index', 1) - 1
        sequential = meta.get('requested_mode') == 'segment_confirm'
        for index, segment in enumerate(source_segments):
            begin, end = spans[index] if index < len(spans) else (index, index + 1)
            if sequential:
                done = index < segment_index or index == segment_index and task.status == 'completed'
                running = index == segment_index and app_status in ('running', 'pending')
                waiting = awaiting and index == segment_index + 1
            else:
                done = task.status == 'completed' or completed_steps >= end
                running = deployment == task.id and begin < step <= end and app_status == 'running'
                waiting = False
            segment_state = 'done' if done else 'waiting_confirm' if waiting else 'running' if running else 'pending'
            if app_status in ('cancelled', 'failed') and not done:
                segment_state = 'skipped' if app_status == 'cancelled' else 'failed'
            task_info['segments'].append({**segment, 'state': segment_state, 'progress': 1 if done else 0})
        # A user confirmation is distinct from the firmware's route completion.
        completion = db.scalar(select(GatewayCommand).where(GatewayCommand.device_id == device.id,
                    GatewayCommand.payload['_app']['completion_of'].astext == task.id)
                    .order_by(GatewayCommand.created_at.desc(), GatewayCommand.seq.desc()).limit(1))
        if completion and completion.status == 'completed':
            task_info.update(state='done', resultNote='user_confirmed')
    location = raw.get('location')
    gps = None
    if isinstance(location, dict):
        gps = {**location, 'lat': location.get('latitude', 0), 'lng': location.get('longitude', 0),
               'acc': location.get('accuracy_m', 0), 'speed': location.get('speed_mps', 0),
               'heading': location.get('heading', 0), 'state': 'fixed',
               'at': int(datetime.fromisoformat(location['recorded_at'].replace('Z', '+00:00')).timestamp()*1000) if location.get('recorded_at') else 0}
    from app.services.app_positions import current_position
    position = current_position(db, hardware)
    # App-relayed GNSS and firmware fixes share a sampling clock. Never let a
    # cached firmware location hide a newer relayed fix or treat history as live GPS.
    if position and hardware.position_recorded_at:
        sampled = hardware.position_recorded_at
        age = (gateway.utc() - sampled).total_seconds()
        if -300 <= age <= 5 and (gps is None or int(sampled.timestamp()*1000) > gps['at']):
            gps = dict(latitude=position['latitude'], longitude=position['longitude'],
                       lat=position['latitude'], lng=position['longitude'], coordinate_system='WGS84',
                       recorded_at=sampled.isoformat(), acc=position['position_accuracy'],
                       speed=position['speed'], heading=position['heading'], state='fixed',
                       at=int(sampled.timestamp()*1000))
    rows = gateway.command_rows(db, device.id)
    safety = next((row for row in rows if row.action in ('arm', 'disarm') and gateway.effective_command_status(row) in ('queued', 'accepted', 'completed')), None)
    state = db.get(GatewayDevice, device.id)
    locked = bool(state and state.status.get('_cloud_app_estop_locked')) or raw.get('device_state') == 'local_locked'
    moving = raw.get('moving') is True and snap['online']
    pulses = [raw.get('e1', 0), raw.get('e2', 0)]
    odo = dict(leftPulse=pulses[0], rightPulse=pulses[1], diffPulse=pulses[0]-pulses[1], traveledM=0, speedMps=0)
    if isinstance(raw.get('odo'), dict):
        odo.update(raw['odo'])
    # No phone anchor or default coordinates ever substitute a device fix.
    return {**raw, **snap, 'deviceId': code, 'battery': hardware.battery if hardware else None,
            'fw': raw.get('fw') or raw.get('firmware_version'), 'odo': odo,
            'batteryPercent': round(hardware.battery) if hardware and hardware.battery is not None else None,
            'tilt': raw.get('tilt'), 'obstacle': raw.get('obstacle'), 'ts': raw.get('ts', 0),
            'estopLocked': locked, 'motion': 'moving' if moving else 'idle',
            'mode': 'safe_stop' if locked else 'manual' if task_info.get('kind') == 'manual' and task_info['state'] == 'running' else 'auto' if task_info['state'] == 'running' else 'manual' if moving else 'standby',
            'stopSource': 'link_loss' if not snap['online'] else 'estop' if locked else 'none',
            'light': raw.get('light'), 'gps': gps, 'position': position, 'task': task_info, 'videoUrl': f'/api/v1/device/video/stream?device_code={code}'}


def app_command(db, user, value):
    try:
        code = resolve_device_code(value)
    except ValueError:
        gateway.fault('bad_request', '需要一致且有效的 device_code')
    value = dict(value)
    for key in ('type', 'kind', 'mode', 'light', 'dir', 'direction', 'action'):
        if isinstance(value.get(key), str):
            value[key] = value[key].lower()
    kind = value.get('type')
    if not isinstance(kind, str):
        gateway.fault('bad_request', '需要命令 type')
    if kind in {'move','manual_stop'}:
        from app.models import CooperationPlan
        from app.services.cooperation import DONE
        for plan in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(DONE))):
            if any(n['target_device_code']==code for n in plan.data['nodes']):
                master=db.get(Device,plan.gateway_id)
                gateway.owned_device(db,user,master.device_code,lock=True)
                gateway.fault('deployment_managed','设备由布设任务管理，请使用布设接口；当前固件尚不支持单桶手动干预',409)
    device = gateway.owned_device(db, user, code, lock=True)
    state = gateway.gateway_state(db, device)
    gateway.require_online(state)
    rows = gateway.command_rows(db, device.id)
    active_task = latest_task(db, device.id)
    safety = next((row for row in rows if row.action in ('arm', 'disarm') and gateway.effective_command_status(row) in ('queued', 'accepted', 'completed')), None)
    locked = bool(state.status.get('_cloud_app_estop_locked')) or state.status.get('device_state') == 'local_locked'
    if locked and kind in ('move', 'task_start', 'recover', 'segment_confirm'):
        gateway.fault('estop_locked', '设备安全停止锁定中，请先解锁', 409)
    if kind == 'resume' and not locked:
        gateway.fault('not_locked', '设备未处于急停锁定中', 409)
    if kind in ('task_cancel', 'task_complete') and (not active_task or gateway.effective_command_status(active_task) not in ('queued', 'accepted', 'completed') and not active_task.payload.get('_app', {}).get('manual_task') or active_task.payload.get('_app', {}).get('cancelled')):
        gateway.fault('no_task', '没有可取消或确认的任务', 409)
    unfinished = bool(active_task and (active_task.payload.get('_app', {}).get('manual_task') or gateway.effective_command_status(active_task) in ('queued', 'accepted') or
                      active_task.status == 'completed' and active_task.payload.get('_app', {}).get('remaining_segments')) and not active_task.payload.get('_app', {}).get('cancelled'))
    if kind == 'task_start' and unfinished:
        gateway.fault('task_running', '已有任务正在执行或等待确认', 409)
    if kind == 'task_cancel' and not unfinished:
        gateway.fault('no_task', '没有运行中或等待确认的任务', 409)
    if kind == 'odo_reset' and (unfinished or state.hold or state.status.get('moving')):
        gateway.fault('busy', '请先停车并结束任务后再清零里程', 409)
    if kind == 'odo_reset' and locked and any(row.action == 'disarm' and row.status in ('queued', 'accepted') for row in rows):
        gateway.fault('busy', '请等待设备确认安全停止后再清零里程', 409)
    if kind == 'move' and unfinished and not active_task.payload.get('_app', {}).get('manual_task'):
        gateway.fault('unsupported_manual_pause', '当前固件不支持自动任务中暂停/微调/续跑，请先 stop 取消任务', 409)
    if kind == 'manual_stop' and (unfinished and not active_task.payload.get('_app', {}).get('manual_task') or state.status.get('deployment_state') == 'deploying'):
        gateway.fault('unsupported_manual_pause', '当前固件不支持自动任务中独立停止微调；请使用 stop 停止并取消任务', 409)
    client = value.get('client_id') or value.get('clientId')
    seq = value.get('request_seq') or value.get('requestSeq')
    # Older App builds do not send sequence fields. Serialize an App-session
    # control identity on the same device row, without trusting a process counter.
    if client is None:
        client = hashlib.sha256(f'app:{user.id}:{db.info.get("app_session", "legacy")}'.encode()).hexdigest()[:32]
        seq = state.control_clients.get(client, {}).get('seq', 0) + 1
    packet = dict(client_id=client, request_seq=seq, pwm=value.get('pwm', 70), duration_ms=value.get('durationMs', value.get('duration_ms', 500)))
    context = {}
    if kind == 'move':
        action = value.get('dir') or value.get('direction') or value.get('action')
        action = {'fwd': 'forward', 'back': 'backward'}.get(action, action)
        if action not in gateway.MOTION:
            gateway.fault('bad_request', 'move 需要 direction=forward/backward/left/right')
        packet['action'] = action
        # A fresh App has no standalone arm button. Arm first, then dispatch only
        # after the matching device ACK; release/stop cancels the pending motion.
        if state.status.get('armed') is not True:
            try:
                motion = Command.model_validate(packet).model_dump(include={'action', 'pwm', 'duration_ms'})
            except ValueError:
                gateway.fault('bad_request', '控制参数超出固件限制')
            pending = next((row for row in rows if row.action == 'arm' and row.user_id == user.id
                           and row.status == 'queued' and row.expires_at > gateway.utc()
                           and row.payload.get('_app', {}).get('next_motion') and row.payload['_app'].get('motion_client') == client
                           and not row.payload['_app'].get('cancelled')), None)
            if pending:
                if seq <= state.control_clients.get(client, {}).get('seq', 0):
                    gateway.fault('stale_operator_request', '控制端请求序号已过期')
                pending.payload = {**pending.payload, '_app': {**pending.payload['_app'], 'next_motion': motion}}
                state.control_clients = {**state.control_clients, client: {'seq': seq, 'user_id': user.id}}
                db.commit()
                return dict(accepted=True, cmdId=pending.id, commandId=pending.id, device_code=code)
            context = {'next_motion': motion, 'motion_client': client}
            if active_task and active_task.payload.get('_app', {}).get('manual_task') and not active_task.payload['_app'].get('cancelled'):
                context.update({key: val for key, val in active_task.payload['_app'].items() if key in ('manual_task','id','kind','lane','targetM','segments')})
            packet['action'] = 'arm'
    elif kind in {'stop', 'manual_stop', 'task_complete', 'task_cancel', 'estop', 'resume', 'odo_reset'}:
        packet['action'] = {'manual_stop': 'stop', 'task_complete': 'stop', 'task_cancel': 'stop', 'estop': 'disarm', 'resume': 'arm', 'odo_reset': 'reset_encoders'}.get(kind, kind)
        context = {'app_action': kind}
        if kind == 'task_complete':
            context['completion_of'] = active_task.id
    elif kind == 'light':
        if 'mode' in value:
            gateway.fault('unsupported_light_mode', '当前固件仅支持灯光自检及自动状态灯效，尚不支持独立 off/on/blink 控制', 409)
        result = gateway.lighting_test(db, user, code)
        return {**result, 'accepted': True, 'cmdId': result['command_id'], 'commandId': result['command_id']}
    elif kind in {'task_start', 'recover', 'segment_confirm'}:
        previous = None
        inherited = {}
        if kind == 'task_start' and value.get('mode') not in (None, 'auto', 'segment_confirm'):
            gateway.fault('bad_request', 'mode 必须为 auto 或 segment_confirm')
        if value.get('light') not in (None, 'off', 'on', 'blink'):
            gateway.fault('bad_request', 'light 必须为 off/on/blink 或 null')
        if kind == 'segment_confirm':
            previous = db.scalar(select(GatewayCommand).where(GatewayCommand.device_id == device.id,
                      GatewayCommand.action == 'deploy').order_by(GatewayCommand.created_at.desc(), GatewayCommand.seq.desc()).limit(1))
            inherited = previous.payload.get('_app', {}) if previous else {}
            if not previous or previous.user_id != user.id or previous.status != 'completed' or not inherited.get('remaining_segments') or inherited.get('cancelled'):
                gateway.fault('segment_not_awaiting_confirmation', '当前没有等待确认的下一段', 409)
            if value.get('taskId') and value['taskId'] != inherited.get('id'):
                gateway.fault('task_identity_mismatch', '确认的任务与当前任务不一致', 409)
        lane = value.get('lane', inherited.get('lane'))
        if kind == 'recover' and lane is None:
            completed_plan = db.scalar(select(GatewayCommand).where(GatewayCommand.device_id == device.id,
                GatewayCommand.action == 'deploy', GatewayCommand.status == 'completed').order_by(GatewayCommand.created_at.desc()).limit(1))
            lane = completed_plan.payload.get('_app', {}).get('lane') if completed_plan else None
        lane = contract.lane(lane)
        steps = value.get('steps')
        if kind == 'task_start' and value.get('kind') == 'recover':
            return app_command(db, user, {**value, 'type': 'recover'})
        if kind == 'task_start' and value.get('kind') == 'manual':
            context = dict(id=str(value.get('id') or uuid4().hex)[:128], kind='manual', manual_task=True,
                           lane=contract.lane(value.get('lane')), targetM=0, segments=[])
            packet['action'] = 'ping' if state.status.get('armed') is True else 'arm'
            command = Command.model_validate(packet)
            result = gateway.queue_command(db, user, code, command, context=context)
            return {**result, 'accepted': True, 'cmdId': result['command_id'], 'commandId': result['command_id']}
        if kind == 'task_start' and value.get('kind') == 'one_touch':
            gateway.fault('unsupported_task_plan', '当前固件不支持该任务的独立生命周期/灯光倒计时；请使用 fixed_distance 或明确的标准 steps', 409)
        flat_segments = None
        if kind == 'task_start' and value.get('kind') == 'fixed_distance':
            steps = fixed_distance_steps(value, check_budget=value.get('mode') != 'segment_confirm')
            flat_segments = value.get('segments') or [{'action': 'fwd', 'value': value.get('targetM')}]
        remaining_segments = []
        if kind == 'segment_confirm':
            steps, *remaining_segments = inherited['remaining_segments']
        elif flat_segments is not None and value.get('mode') == 'segment_confirm':
            batches = [fixed_distance_steps({'segments': [segment]}) for segment in flat_segments]
            steps, *remaining_segments = batches
        elif kind == 'task_start' and value.get('kind') in {'segmented', 'segments', 'segmented_route'}:
            segments = value.get('segments')
            if segments is None and isinstance(steps, list):
                segments = [[step] for step in steps]
            if not isinstance(segments, list) or not 1 <= len(segments) <= 12:
                gateway.fault('bad_request', '分段任务需要1–12个segments，每段为steps数组')
            try:
                segments = [[Step.model_validate(step).model_dump() for step in segment] for segment in segments]
            except (ValueError, TypeError):
                gateway.fault('bad_request', '分段路线无效')
            if any(not 1 <= len(segment) <= 12 or route_budget(segment) > 120000 for segment in segments):
                gateway.fault('route_exceeds_firmware_budget', '每段路线需满足固件120秒预算')
            steps, *remaining_segments = segments
        if kind == 'recover':
            previous = db.scalar(select(GatewayCommand).where(GatewayCommand.device_id == device.id,
                    GatewayCommand.action == 'deploy', GatewayCommand.status == 'completed').order_by(GatewayCommand.created_at.desc()).limit(1))
            if not previous or not previous.payload.get('steps'):
                gateway.fault('recovery_route_unavailable', '没有已完成且可反向回收的路线', 409)
            if previous.payload.get('_app', {}).get('recover'):
                gateway.fault('already_home', '上一条回收路线已完成，请勿重复回收', 409)
            if steps is None:
                moved = db.scalar(select(GatewayCommand.id).where(GatewayCommand.device_id == device.id,
                    GatewayCommand.action.in_(gateway.MOTION), GatewayCommand.created_at > previous.created_at).limit(1))
                if moved:
                    gateway.fault('recovery_route_required', '布设后发生过手动位移，不能直接反向旧路线；请提供经现场确认的回收 steps', 409)
                if any(step['action'] in {'left', 'right'} for step in previous.payload['steps']):
                    gateway.fault('recovery_route_required', '单轮枢轴转向无法用相反转向精确倒放，请提供经现场确认的回收 steps', 409)
                inverse = {'forward': 'backward', 'backward': 'forward', 'wait': 'wait'}
                steps = [{**step, 'action': inverse[step['action']]} for step in reversed(previous.payload['steps'])]
        elif steps is None and value.get('kind') == 'fixed_distance':
            steps = fixed_distance_steps(value)
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
            gateway.fault('unsupported_task_plan', '当前固件需要 1–12 段明确 steps；不能根据未知路线编造导航任务', 409)
        try:
            steps = [Step.model_validate(step).model_dump() for step in steps]
        except ValueError:
            gateway.fault('bad_request', '路线字段超出固件范围')
        if route_budget(steps) > 120000:
            gateway.fault('route_exceeds_firmware_budget', '当前固件整条路线时长预算不能超过 120 秒', 409)
        context = {'id': inherited.get('id') or str(value.get('id') or uuid4().hex)[:128],
                   'kind': inherited.get('kind') or value.get('kind', 'recover' if kind == 'recover' else 'custom_route'),
                   'lane': lane, 'recover': kind == 'recover', 'remaining_segments': remaining_segments,
                   'segment_index': inherited.get('segment_index', 0) + 1,
                   'segment_total': inherited.get('segment_total', len(remaining_segments) + 1)}
        context.update({key: inherited[key] for key in ('segments', 'segment_spans', 'targetM', 'requested_mode', 'requested_light') if key in inherited})
        if flat_segments is not None:
            context['segments'] = [{**segment, 'action': str(segment['action']).lower()} for segment in flat_segments]
            context['targetM'] = sum(segment['value'] for segment in flat_segments if str(segment['action']).lower() in ('fwd', 'forward'))
            cursor, spans = 0, []
            for segment in flat_segments:
                count = len(fixed_distance_steps({'segments': [segment]}, check_budget=False))
                spans.append([cursor, cursor + count])
                cursor += count
            context['segment_spans'] = spans
        # App preferences are traceable metadata; firmware owns automatic light effects.
        for preference in ('mode', 'light'):
            if isinstance(value.get(preference), str):
                context['requested_' + preference] = value[preference][:64]
        if kind == 'segment_confirm':
            previous.payload = {**previous.payload, '_app': {**inherited, 'remaining_segments': []}}
        if state.status.get('armed') is True:
            packet.update(action='deploy', steps=steps)
        else:
            packet['action'] = 'arm'
            context['next_steps'] = steps
    else:
        gateway.fault('unsupported_command', '当前设备协议不支持此命令', 409)
    try:
        command = Command.model_validate(packet)
    except ValueError:
        gateway.fault('bad_request', '控制参数超出固件限制')
    result = gateway.queue_command(db, user, code, command, context=context)
    return {**result, 'cmdId': result['command_id'], 'commandId': result['command_id'], 'accepted': True, 'device_code': code, 'deviceId': code}


def store_record(db, user, kind, value, idempotency_key=None, jpeg=None):
    value = dict(value)
    # Validate before storing JSONB: pagination must never cast arbitrary strings.
    for key in ('startedAt', 'finishedAt', 'capturedAt'):
        if key in value and (type(value[key]) is not int or not 0 <= value[key] <= 253402300799999):
            gateway.fault('bad_request', key + ' 必须为毫秒时间戳整数')
    for key in ('targetM', 'traveledM'):
        if key in value and (type(value[key]) not in (int, float) or not 0 <= value[key] <= 1000000):
            gateway.fault('bad_request', key + ' 必须为非负有限数值（米）')
    if kind == 'task' and value.get('startedAt') is not None and value.get('finishedAt') and value['finishedAt'] < value['startedAt']:
        gateway.fault('bad_request', 'finishedAt 不能早于 startedAt')
    external = idempotency_key or value.get('id') or uuid4().hex
    if not isinstance(external, str) or not 1 <= len(external) <= 128:
        gateway.fault('bad_request', '记录 id / Idempotency-Key 无效')
    try:
        canonical = gateway.compact(value)
    except (ValueError, TypeError, UnicodeError):
        gateway.fault('bad_request', '记录包含无效数值或文本')
    fingerprint = hashlib.sha256(canonical + (jpeg or b'')).hexdigest()
    # A user lock serializes record idempotency and user-device binding changes.
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    existing = db.scalar(select(AppRecord).where(AppRecord.user_id == user.id, AppRecord.kind == kind, AppRecord.external_id == external))
    if existing:
        if existing.fingerprint != fingerprint:
            gateway.fault('idempotency_conflict', '同一记录标识的内容不一致', 409)
        return public_record(db, existing), False
    device = None
    if kind not in ('feedback', 'warning'):
        try:
            code = resolve_device_code(value)
        except ValueError:
            gateway.fault('bad_request', '记录需要一致且有效的 device_code')
        device = gateway.owned_device(db, user, code, lock=True)
        contract.lane(value.get('lane'))
    elif kind == 'feedback' and (not isinstance(value.get('content') or value.get('message'), str) or not 1 <= len(value.get('content') or value.get('message')) <= 10000):
        gateway.fault('bad_request', '反馈需要 content 或 message')
    record_row = AppRecord(external_id=external, user_id=user.id, device_id=device.id if device else None,
                          kind=kind, payload=value, fingerprint=fingerprint)
    db.add(record_row)
    if kind == 'warning':
        contract.lane(value.get('lane'))
        if not isinstance(value.get('title'), str) or not 1 <= len(value['title']) <= 200 or not isinstance(value.get('eventLabel'), str):
            gateway.fault('bad_request', '预警需要 title（1–200字符）和 eventLabel')
        lat, lng = value.get('lat'), value.get('lng')
        snapshot = contract.get_record(db, user, 'snapshot', value['snapshotId']) if isinstance(value.get('snapshotId'), str) else None
        if lat is None and lng is None and snapshot and snapshot.event_id:
            location = point_json(db, db.get(Event, snapshot.event_id).location)
            lng, lat = location['coordinates']
        else:
            lng, lat = contract.coordinates(lng, lat, inverse=True)
        try:
            data = EventCreate(latitude=lat, longitude=lng, lane=contract.lane(value.get('lane')),
                               title=value['title'], description=value.get('description'), event_type='road_maintenance', source='worker')
        except ValueError:
            gateway.fault('bad_request', '预警字段无效')
        event = create_event(db, data, commit=False)
        record_row.event_id = event.id
        record_row.device_id = snapshot.device_id if snapshot else None
        record_row.media_id = snapshot.media_id if snapshot else None
    if kind == 'snapshot':
        source_location = None
        if jpeg is None:
            frame = gateway.frames.get(device.id)
            if not frame or (gateway.utc() - frame['at']).total_seconds() * 1000 + frame.get('source_age_ms', 0) > 10000:
                latest = db.scalar(select(GatewayMedia).where(GatewayMedia.device_id == device.id).order_by(GatewayMedia.created_at.desc()).limit(1))
                if latest is None or (gateway.utc() - latest.created_at).total_seconds() > 10:
                    gateway.fault('camera_frame_unavailable', '没有真实相机帧；请先开启预览或完成设备拍照', 409)
                jpeg = latest.content
                source_location = latest.image_metadata.get('location')
            else:
                jpeg = frame['jpeg']
                source_location = frame['metadata'].get('location')
        if not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
            gateway.fault('invalid_image', '快照必须是 JPEG 图片')
        media = GatewayMedia(id=uuid4().hex, device_id=device.id, content=jpeg, sha256=hashlib.sha256(jpeg).hexdigest(), image_metadata=value, created_at=gateway.utc())
        db.add(media)
        db.flush()
        record_row.media_id = media.id
        lat, lng = value.get('lat'), value.get('lng')
        if lat is not None or lng is not None:
            lng, lat = contract.coordinates(lng, lat, inverse=True)
        if lat is None and lng is None:
            if isinstance(source_location, dict):
                lat, lng = source_location.get('latitude'), source_location.get('longitude')
        if lat is not None or lng is not None:
            try:
                event_data = EventCreate(latitude=lat, longitude=lng, lane=contract.lane(value.get('lane')), event_type='road_maintenance',
                    title=('作业人员上报：' + str(value.get('taskName') or value.get('eventLabel') or '现场快照'))[:200], source='worker')
            except ValueError:
                gateway.fault('bad_request', '风险位置必须为有效 GCJ-02 经纬度（云端转换后存储）')
            event = create_event(db, event_data, commit=False)
            record_row.event_id = event.id
    if kind == 'task':
        command_id = value.get('commandId') or value.get('command_id')
        if command_id:
            command = db.get(GatewayCommand, command_id)
            if not command or command.device_id != device.id or command.user_id != user.id:
                gateway.fault('command_not_owned', '任务记录的指令不属于当前用户设备', 403)
    record(db, 'app_' + kind + '_uploaded', kind, details={'external_id': external, 'device_id': device.id if device else None})
    db.commit()
    db.refresh(record_row)
    if record_row.event_id:
        event = db.get(Event, record_row.event_id)
        db.refresh(event)
        hub.publish('event_created', {'event': public_event(db, event)})
    return public_record(db, record_row), True


def public_record(db, row):
    device = db.get(Device, row.device_id) if row.device_id else None
    return {**row.payload, **({'device_code': device.device_code, 'deviceId': device.device_code} if device else {}),
            'id': row.external_id, 'recordId': row.id, 'uploaded': True,
            'createdAt': int(row.created_at.timestamp() * 1000), 'eventId': row.event_id,
            'url': f'/api/v1/media/{row.media_id}.jpg' if row.media_id else None}


def risk_list(db, user, lat, lng, radius):
    own = select(AppRecord.event_id).where(AppRecord.user_id == user.id, AppRecord.kind.in_(('snapshot', 'warning')))
    query = select(Event, func.ST_X(Event.location), func.ST_Y(Event.location)).where(
            or_(Event.event_status == 'active', (Event.event_status == 'pending') & Event.id.in_(own)),
            or_(Event.expire_at.is_(None), Event.expire_at > gateway.utc()))
    if (lat is None) != (lng is None):
        gateway.fault('bad_request', 'lat 与 lng 必须同时提供')
    if lat is not None:
        from geoalchemy2 import WKTElement
        lng, lat = contract.coordinates(lng, lat, inverse=True)
        point = WKTElement(f'POINT({lng} {lat})', srid=4326)
        query = query.where(func.ST_DWithin(cast(Event.location, Geography), cast(point, Geography), radius * 1000))
    result = []
    for event, longitude, latitude in db.execute(query.order_by(Event.created_at.desc(), Event.id.desc()).limit(200)):
        longitude, latitude = contract.coordinates(longitude, latitude)
        snapshot = db.scalar(select(AppRecord).where(AppRecord.event_id == event.id, AppRecord.kind.in_(('snapshot', 'warning'))).order_by(AppRecord.created_at.desc()).limit(1))
        image_url = f'/api/v1/media/{snapshot.media_id}.jpg' if snapshot and snapshot.media_id else None
        video_url = None
        if snapshot and snapshot.device_id:
            frame = gateway.frames.get(snapshot.device_id, fresh=True)
            if frame and (gateway.utc() - frame['at']).total_seconds() * 1000 + frame.get('source_age_ms', 0) <= 2000:
                device = db.scalar(select(Device).join(DeviceBinding).where(Device.id == snapshot.device_id,
                    Device.enabled.is_(True), DeviceBinding.user_id == user.id, DeviceBinding.binding_status == 'active'))
                state = db.get(GatewayDevice, device.id) if device else None
                if (state and state.server_session == gateway.SERVER_SESSION and gateway.online(state)
                        and state.status.get('video_capable') is True and state.status.get('camera_online') is True):
                    video_url = f'/api/v1/device/video/stream?device_code={device.device_code}'
        result.append(dict(id=str(event.id), title=event.title, description=event.description, lat=latitude, lng=longitude,
                    type={'vehicle_breakdown': 'breakdown', 'road_maintenance': 'construction',
                          'facility_repair': 'construction', 'temporary_construction': 'construction'}.get(event.event_type, 'other'),
                    occurredAt=snapshot.payload.get('capturedAt', contract.milliseconds(event.created_at)) if snapshot else contract.milliseconds(event.created_at),
                    hasPhoto=bool(image_url), hasVideo=bool(video_url),
                    photoUrls=[image_url] if image_url else [], videoUrl=video_url,
                    lane=event.lane, source=event.source, status=event.event_status, severity=event.severity,
                    timestamp=int(event.created_at.timestamp() * 1000), createdAt=int(event.created_at.timestamp() * 1000),
                    imageUrl=image_url,
                    confirmed=event.event_status == 'active'))
    return result
