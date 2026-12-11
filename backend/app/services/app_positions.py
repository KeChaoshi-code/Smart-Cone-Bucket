"""App position relay; device communication and control sessions stay independent."""
from datetime import timezone
import hashlib
import json

from sqlalchemy import select

from app.core.errors import APIError
from app.models import (ConeOperation, ConeOperationDevice, CooperationPlan, Device,
                        DeviceBinding, DevicePosition, DeviceStatus, GatewayDevice,
                        OperationLog, User)
from app.realtime.hub import hub
from app.schemas.api import PositionReport
from app.services import cooperation, gateway
from app.services.app_contract import coordinates
from app.services.audit import record
from app.services.cone_rules import ACTIVE
from app.services.devices import persist_position
from app.services.serializers import point_json, public_device, public_position, public_status


def current_position(db, status):
    point = point_json(db, status.current_position) if status else None
    if point is None:
        return None
    longitude, latitude = point['coordinates']
    return dict(longitude=longitude, latitude=latitude, coordinate_system='WGS84',
                recorded_at=status.position_recorded_at, position_accuracy=status.position_accuracy,
                speed=status.speed, heading=status.heading)


def owned_cone(db, user, code, category):
    # Serialize with bind/unbind. Lock hardware in ID order, then read membership
    # again so an assignment completed while waiting cannot authorize old owners.
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    binding = db.scalar(select(DeviceBinding).where(DeviceBinding.user_id == user.id,
        DeviceBinding.binding_status == 'active'))
    if binding is None:
        raise APIError(403, 'device_not_bound', '请先绑定主锥桶')
    target = db.scalar(select(Device).where(Device.device_code == code))
    if target is None:
        raise APIError(404, 'unknown_device', '设备尚未登记')
    devices = {row.id: row for row in db.scalars(select(Device).where(
        Device.id.in_({binding.device_id, target.id})).order_by(Device.id).with_for_update()
        .execution_options(populate_existing=True))}
    master, target = devices[binding.device_id], devices[target.id]
    if not master.enabled or not target.enabled:
        raise APIError(403, 'device_disabled', '主桶或目标锥桶已停用')
    if master.device_type != 'master_cone' or target.device_type != category:
        raise APIError(400, 'device_type_mismatch', '上报类型与登记信息或主桶绑定不一致')
    if target.id == master.id:
        return target, binding
    if target.device_type != 'slave_cone':
        raise APIError(403, 'device_not_bound', '只能上报绑定主桶及其从桶的位置')
    operation_master = db.scalar(select(ConeOperation.master_device_id).join(ConeOperationDevice).where(
        ConeOperationDevice.device_id == target.id, ConeOperation.operation_status.in_(ACTIVE)))
    if operation_master is not None and operation_master != master.id:
        raise APIError(403, 'slave_not_owned', '从桶已属于其他主桶的活动作业')
    for plan in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(cooperation.DONE))):
        if plan.gateway_id != master.id and any(n['target_device_code'] == code for n in plan.data['nodes']):
            raise APIError(403, 'slave_not_owned', '从桶已参与其他主桶的布设任务')
    state = db.get(GatewayDevice, master.id)
    reported = bool(state and state.server_session == gateway.SERVER_SESSION
                    and cooperation.capable(master, state)
                    and any(s.get('device_code') == code and s.get('device_type') == 'slave_cone'
                            for s in state.status.get('slaves', [])))
    if operation_master != master.id and not reported:
        raise APIError(403, 'slave_not_owned', '目标不是绑定主桶上报的从桶或活动作业成员')
    return target, binding


def result(db, device, data, position, status, updated, duplicate):
    return dict(device_code=device.device_code, device_type=device.device_type,
                sample_id=data.sample_id, coordinate_system='WGS84', source='app_relay',
                duplicate=duplicate, current_position_updated=updated,
                position=public_position(db, position), current_status=public_status(db, status))


def report(db, user, data):
    device, binding = owned_cone(db, user, data.device_code, data.device_type)
    values = data.model_dump(mode='json')
    values['recorded_at'] = data.recorded_at.astimezone(timezone.utc).isoformat()
    fingerprint = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    key = hashlib.sha256(f'app-position:{user.id}:{device.id}:{data.sample_id}'.encode()).hexdigest()
    previous = db.scalar(select(OperationLog).where(OperationLog.idempotency_key == key))
    if previous:
        if previous.payload_fingerprint != fingerprint:
            raise APIError(409, 'position_sample_conflict', '同一采样编号已用于不同的位置数据')
        position = db.get(DevicePosition, previous.details['position_id'])
        return result(db, device, data, position, db.get(DeviceStatus, device.id), False, True), False
    longitude, latitude = data.longitude, data.latitude
    if data.coordinate_system == 'GCJ-02':
        longitude, latitude = coordinates(longitude, latitude, inverse=True)
    sample = PositionReport(latitude=latitude, longitude=longitude, recorded_at=data.recorded_at,
        speed=data.speed, heading=data.heading, position_accuracy=data.position_accuracy)
    position, status, updated = persist_position(db, device, sample)
    db.flush()
    # Location evidence may update positioning alarms; it never renews a device
    # heartbeat, gateway last_seen, firmware sequence or movement permission.
    from app.services.alarms import evaluate_device
    evaluate_device(db, device, status)
    record(db, 'app_position_reported', 'device', device.id, actor=('web', user.id),
           details={'position_id': position.id, 'device_id': device.id,
                    'master_device_id': binding.device_id, 'source': 'app_relay',
                    'input_coordinate_system': data.coordinate_system, 'recorded_at': values['recorded_at']},
           idempotency_key=key, payload_fingerprint=fingerprint)
    db.commit()
    db.refresh(position)
    db.refresh(status)
    response = result(db, device, data, position, status, updated, False)
    notification = {'device': public_device(device), 'position': response['position'],
                    'current_status': response['current_status'], 'current_position_updated': updated,
                    'source': 'app_relay'}
    hub.publish('device_position_updated', notification)
    hub.publish_to_user(user.id, 'device_position_updated', notification, binding_id=binding.id)
    return response, True
