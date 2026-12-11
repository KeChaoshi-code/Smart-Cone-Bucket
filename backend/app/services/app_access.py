"""Small authorization overlay on existing resources, without a second task system."""
from sqlalchemy import or_, select
from app.core.errors import APIError
from app.models import Alarm, ConeOperation, ConeOperationDevice, Device, TriangleTask
from app.services.bindings import active_binding
from app.services.cone_rules import ACTIVE


def app_scoped(db):
    return getattr(db, 'info', {}).get('app_user_id') is not None


def bound_device_id(db, *, lock=False, expected_type=None):
    if not app_scoped(db):
        return None
    binding = active_binding(db, db.info['app_user_id'], lock=lock)
    query = select(Device).where(Device.id == binding.device_id)
    # Holding the user row serializes unbinding. Leave device/operation lock
    # ordering to the existing task services (cones lock operation before device).
    device = db.scalar(query)
    if device is None or not device.enabled:
        raise APIError(403, 'DEVICE_DISABLED', '绑定设备已停用')
    if device.device_type not in {'triangle', 'master_cone'} or expected_type and device.device_type != expected_type:
        raise APIError(409, 'DEVICE_TYPE_MISMATCH', '绑定设备类型不适用于当前业务')
    return device.id


def device_scope(db):
    own = bound_device_id(db)
    return select(Device.id).where(or_(Device.id == own, Device.id.in_(
        select(ConeOperationDevice.device_id).join(ConeOperation).where(
            ConeOperation.master_device_id == own, ConeOperation.operation_status.in_(ACTIVE)))))


def own_triangle(db, task_id):
    task = db.get(TriangleTask, task_id)
    if task is None:
        raise APIError(404, 'TASK_NOT_FOUND', '三角牌任务不存在')
    if task.device_id != bound_device_id(db):
        raise APIError(403, 'DEVICE_NOT_BOUND_TO_USER', '任务不属于当前绑定设备')


def own_cone(db, operation_id):
    operation = db.get(ConeOperation, operation_id)
    if operation is None:
        raise APIError(404, 'CONE_OPERATION_NOT_FOUND', '锥桶作业不存在')
    if operation.master_device_id != bound_device_id(db):
        raise APIError(403, 'DEVICE_NOT_BOUND_TO_USER', '作业不属于当前绑定主锥桶')


def alarm_visible(db, row):
    own = bound_device_id(db)
    if row.device_id == own:
        return True
    return bool(row.cone_operation_id and db.scalar(select(ConeOperation.id).where(
        ConeOperation.id == row.cone_operation_id, ConeOperation.master_device_id == own)))


def authorize_request(db, request):
    if not app_scoped(db):
        return
    path, method = request.url.path, request.method
    params = request.path_params
    for name in {'device_id', 'task_id', 'operation_id', 'alarm_id'} & params.keys():
        try:
            identifier = int(params[name])
            if not 0 < identifier <= 9223372036854775807:
                raise ValueError()
        except (TypeError, ValueError):
            raise APIError(422, 'INVALID_RESOURCE_ID', '资源编号必须为正整数') from None
    if path == '/api/v1/my-device' or path.startswith('/api/v1/device-bindings/'):
        return
    if path.startswith('/api/v1/triangle-tasks'):
        bound_device_id(db, lock=method != 'GET', expected_type=None if method=='GET' and 'task_id' not in params else 'triangle')
        if 'task_id' in params:
            own_triangle(db, int(params['task_id']))
        return
    if path.startswith('/api/v1/cone-operations'):
        bound_device_id(db, lock=method != 'GET', expected_type=None if method=='GET' and 'operation_id' not in params else 'master_cone')
        if 'operation_id' in params:
            own_cone(db, int(params['operation_id']))
        return
    if method == 'GET' and path.startswith(('/api/v1/devices', '/api/v1/device-statuses')):
        if 'device_id' in params and db.scalar(device_scope(db).where(Device.id == int(params['device_id']))) is None:
            raise APIError(403, 'DEVICE_NOT_BOUND_TO_USER', '设备不属于当前用户或其作业编组')
        return
    if path.startswith('/api/v1/alarms'):
        bound_device_id(db, lock=method != 'GET')
        if 'alarm_id' in params:
            row = db.get(Alarm, int(params['alarm_id']))
            if row is None:
                raise APIError(404, 'ALARM_NOT_FOUND', '告警不存在')
            if not alarm_visible(db, row):
                raise APIError(403, 'DEVICE_NOT_BOUND_TO_USER', '告警不属于当前绑定设备')
        return
    # Road incidents are shared situational information, not private device data.
    if path == '/api/v1/events' and method in {'GET', 'POST'}:
        return
    if method == 'GET' and path.startswith('/api/v1/events/') and len(path.rstrip('/').split('/')) == 5:
        return
    raise APIError(403, 'APP_SCOPE_REQUIRED', 'App 凭证不能访问全局管理功能')
