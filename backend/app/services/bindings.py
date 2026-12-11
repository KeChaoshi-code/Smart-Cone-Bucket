"""Device identification and serialized, soft, one-to-one App bindings."""
from collections import OrderedDict
from threading import Lock
import time
from sqlalchemy import select
from app.core.errors import APIError
from app.core.security import verify_password
from app.core.accounts import require_account_client
from app.models import Device, DeviceBinding, User
from app.services.audit import record

IDENTITY_FIELDS = {'device_code', 'device_type', 'binding_code'}


def identify_device(device, data):
    """Run after Device Token authentication and before any business mutation."""
    if getattr(data, 'device_code', None) is not None and data.device_code != device.device_code:
        raise APIError(409, 'DEVICE_IDENTITY_MISMATCH', '路径与请求中的设备编号不一致')
    if getattr(data, 'device_type', None) is not None and data.device_type != device.device_type:
        raise APIError(409, 'DEVICE_TYPE_MISMATCH', '设备类型与登记信息不一致')
    code = getattr(data, 'binding_code', None)
    if code is not None and not verify_password(code, device.binding_code_hash or ''):
        from app.services.binding_secrets import configure
        configure(device, code)
    elif code is not None and not getattr(device, 'binding_code_ciphertext', None):
        from app.services.binding_secrets import remember
        remember(device, code)


def active_binding(db, user_id, *, lock=False):
    if lock:
        db.scalar(select(User).where(User.id == user_id).with_for_update())
    binding = db.scalar(select(DeviceBinding).where(
        DeviceBinding.user_id == user_id, DeviceBinding.binding_status == 'active'))
    if binding is None:
        raise APIError(404, 'BINDING_NOT_FOUND', '当前用户尚未绑定设备')
    return binding


def has_binding_history(db, user_id):
    # Soft unbinding must never promote an App account back to global Web access.
    return db.scalar(select(DeviceBinding.id).where(DeviceBinding.user_id == user_id).limit(1)) is not None


def device_binding_state(db, device_id):
    """Authoritative ownership, independent of device connectivity or command ACKs."""
    binding = db.scalar(select(DeviceBinding).where(
        DeviceBinding.device_id == device_id, DeviceBinding.binding_status == 'active'))
    return dict(status='bound' if binding else 'unbound',
                binding_id=binding.id if binding else None,
                user_id=binding.user_id if binding else None)


_attempts = OrderedDict()
_attempt_lock = Lock()


def binding_attempt(user_id, device_code, *, now=None):
    now = time.monotonic() if now is None else now
    key = (user_id, device_code)
    with _attempt_lock:
        started, count = _attempts.pop(key, (now, 0))
        if now - started >= 300:
            started, count = now, 0
        _attempts[key] = (started, count + 1)
        while len(_attempts) > 4096:
            _attempts.popitem(last=False)
        if count >= 10:
            raise APIError(429, 'BINDING_RATE_LIMITED', '绑定尝试过于频繁，请稍后重试')


def bind_device(db, user, data):
    require_account_client(user, 'app')
    binding_attempt(user.id, data.device_code)
    # Every bind/unbind uses user -> device order; unique indexes are the final guard.
    db.scalar(select(User).where(User.id == user.id).with_for_update())
    device = db.scalar(select(Device).where(Device.device_code == data.device_code).with_for_update())
    if device is None:
        raise APIError(404, 'DEVICE_NOT_FOUND', '设备尚未由管理员登记')
    if device.device_type not in {'triangle', 'master_cone'}:
        raise APIError(409, 'DEVICE_TYPE_MISMATCH', 'App 只能直接绑定三角牌或主锥桶')
    if not device.enabled:
        raise APIError(403, 'DEVICE_DISABLED', '设备已停用')
    if not verify_password(data.binding_code, device.binding_code_hash or ''):
        raise APIError(403, 'INVALID_BINDING_CODE', '设备绑定码无效')
    if db.scalar(select(DeviceBinding.id).where(DeviceBinding.user_id == user.id, DeviceBinding.binding_status == 'active')) is not None:
        raise APIError(409, 'USER_ALREADY_BOUND', '用户已存在有效设备绑定')
    if db.scalar(select(DeviceBinding.id).where(DeviceBinding.device_id == device.id, DeviceBinding.binding_status == 'active')) is not None:
        raise APIError(409, 'DEVICE_ALREADY_BOUND', '该设备已绑定其他用户')
    binding = DeviceBinding(user_id=user.id, device_id=device.id, binding_status='active')
    db.add(binding)
    db.flush()
    record(db, 'bound', 'device_binding', binding.id, actor=('web', user.id), details={'device_id': device.id})
    db.commit()
    db.refresh(binding)
    return binding, device


def unbind_device(db, identifier, user):
    binding = db.get(DeviceBinding, identifier)
    if binding is None:
        raise APIError(404, 'BINDING_NOT_FOUND', '绑定记录不存在')
    if user.id != binding.user_id and user.role != 'admin':
        raise APIError(403, 'FORBIDDEN', '只能解除自己的设备绑定')
    db.scalar(select(User).where(User.id == binding.user_id).with_for_update())
    db.scalar(select(Device).where(Device.id == binding.device_id).with_for_update())
    binding = db.scalar(select(DeviceBinding).where(DeviceBinding.id == identifier).with_for_update().execution_options(populate_existing=True))
    if binding.binding_status != 'inactive':
        from app.services.gateway import cancel_binding_control
        cancel_binding_control(db, binding.device_id)
        binding.binding_status = 'inactive'
        record(db, 'unbound', 'device_binding', binding.id, details={'device_id': binding.device_id})
        db.commit()
        db.refresh(binding)
    return binding


def public_binding(binding, user, device):
    return {'binding_id': binding.id, 'binding_status': binding.binding_status,
            'user': {'id': user.id, 'username': user.username},
            'device': {'id': device.id, 'device_code': device.device_code, 'device_type': device.device_type},
            'created_at': binding.created_at, 'updated_at': binding.updated_at}


def list_bindings(db, limit, offset, binding_status=None):
    query = select(DeviceBinding, User, Device).join(
        User, User.id == DeviceBinding.user_id).join(Device, Device.id == DeviceBinding.device_id)
    if binding_status is not None:
        query = query.where(DeviceBinding.binding_status == binding_status)
    return [public_binding(binding, user, device) for binding, user, device in
            db.execute(query.order_by(DeviceBinding.id.desc()).limit(limit).offset(offset))]


def assign_binding(db, data, admin):
    """Atomically replace up to two bindings, preserving history and device tasks.

    All users are locked in ID order before all devices, matching bind/unbind's
    user -> device order. Re-read after locking and reject stale UI snapshots.
    No private connection is invalidated until the caller sees a successful commit.
    """
    def current(column, identifier):
        return db.scalar(select(DeviceBinding).where(
            column == identifier, DeviceBinding.binding_status == 'active')
            .execution_options(populate_existing=True))

    user_binding = current(DeviceBinding.user_id, data.user_id)
    device_binding = current(DeviceBinding.device_id, data.device_id)
    user_ids = {data.user_id} | ({device_binding.user_id} if device_binding else set())
    device_ids = {data.device_id} | ({user_binding.device_id} if user_binding else set())
    users = {row.id: row for row in db.scalars(select(User).where(User.id.in_(user_ids))
             .order_by(User.id).with_for_update().execution_options(populate_existing=True))}
    devices = {row.id: row for row in db.scalars(select(Device).where(Device.id.in_(device_ids))
               .order_by(Device.id).with_for_update().execution_options(populate_existing=True))}
    user, device = users.get(data.user_id), devices.get(data.device_id)
    if user is None:
        raise APIError(404, 'USER_NOT_FOUND', '用户不存在')
    if not user.enabled:
        raise APIError(409, 'USER_DISABLED', '停用用户不能建立绑定')
    require_account_client(user, 'app')
    if device is None:
        raise APIError(404, 'DEVICE_NOT_FOUND', '设备不存在')
    if not device.enabled:
        raise APIError(409, 'DEVICE_DISABLED', '停用设备不能建立绑定')
    if device.device_type not in {'triangle', 'master_cone'}:
        raise APIError(409, 'DEVICE_TYPE_MISMATCH', 'App 只能直接绑定三角牌或主锥桶')
    user_binding = current(DeviceBinding.user_id, data.user_id)
    device_binding = current(DeviceBinding.device_id, data.device_id)
    if ((user_binding.id if user_binding else None) != data.expected_user_binding_id or
            (device_binding.id if device_binding else None) != data.expected_device_binding_id):
        raise APIError(409, 'STALE_BINDING', '绑定关系已变化，请刷新并重新确认')
    if user_binding is not None and user_binding.device_id == device.id:
        return user_binding, user, device, set()

    replaced = {row.id: row for row in (user_binding, device_binding) if row is not None}
    affected_users = {user.id} | {row.user_id for row in replaced.values()}
    from app.services.gateway import cancel_binding_control
    for device_id in device_ids:
        cancel_binding_control(db, device_id)
    for row in replaced.values():
        row.binding_status = 'inactive'
        record(db, 'unbound', 'device_binding', row.id, actor=('web', admin.id),
               description='管理员调整设备绑定', details={'user_id': row.user_id, 'device_id': row.device_id})
    # Release both partial unique keys before inserting their replacement.
    db.flush()
    binding = DeviceBinding(user_id=user.id, device_id=device.id, binding_status='active')
    db.add(binding)
    db.flush()
    record(db, 'binding_assigned', 'device_binding', binding.id, actor=('web', admin.id),
           description=f'管理员设置绑定：{user.username} ↔ {device.device_code}', details={'user_id': user.id, 'device_id': device.id,
                                                   'replaced_binding_ids': sorted(replaced)})
    db.commit()
    db.refresh(binding)
    return binding, user, device, affected_users
