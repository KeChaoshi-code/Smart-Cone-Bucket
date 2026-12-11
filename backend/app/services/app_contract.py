"""App JSON boundary. Native Web and firmware retain their own contracts."""
import math
from sqlalchemy import BigInteger, case, cast, func, select

from app.core.errors import APIError
from app.models import AppRecord, Device


def milliseconds(value):
    return int(value.timestamp() * 1000) if value else 0


def profile(user):
    from app.core.accounts import account_type
    return dict(id=f'u-{user.id}', name=user.username, username=user.username,
                role=user.role, phone=None, account_type=account_type(user))


def lane(value):
    if value is None or type(value) is int and value == 0:
        return None
    if type(value) is not int or not 1 <= value <= 8:
        raise APIError(400, 'bad_request', 'lane 必须为 0（未标注）、null 或 1–8 的整数')
    return value


def coordinates(lng, lat, *, inverse=False):
    """Same MIT coordtransform formula as frontend/src/map/coordinates.ts.

    Internet-map display coordinates only; never used for motor navigation.
    """
    if type(lng) not in (int, float) or type(lat) not in (int, float) or not -180 <= lng <= 180 or not -90 <= lat <= 90:
        raise APIError(400, 'bad_request', '需要有效且完整的 lat/lng 坐标')
    if not (73.66 < lng < 135.05 and 3.86 < lat < 53.55):
        return lng, lat
    if inverse:
        x, y = lng, lat
        for _ in range(12):
            converted_x, converted_y = coordinates(x, y)
            dx, dy = converted_x - lng, converted_y - lat
            x, y = x - dx, y - dy
            if max(abs(dx), abs(dy)) < 1e-9:
                break
        return x, y
    x, y = lng - 105, lat - 35
    p = math.pi
    common = (20 * math.sin(6*x*p) + 20 * math.sin(2*x*p)) * 2/3
    dy = -100 + 2*x + 3*y + .2*y*y + .1*x*y + .2*math.sqrt(abs(x)) + common
    dy += (20*math.sin(y*p) + 40*math.sin(y/3*p)) * 2/3
    dy += (160*math.sin(y/12*p) + 320*math.sin(y*p/30)) * 2/3
    dx = 300 + x + 2*y + .1*x*x + .1*x*y + .1*math.sqrt(abs(x)) + common
    dx += (20*math.sin(x*p) + 40*math.sin(x/3*p)) * 2/3
    dx += (150*math.sin(x/12*p) + 300*math.sin(x/30*p)) * 2/3
    radians = lat / 180 * p
    magic = 1 - .00669342162296594323 * math.sin(radians)**2
    root = math.sqrt(magic)
    return (lng + dx*180/(6378245/root*math.cos(radians)*p),
            lat + dy*180/(6378245*(1-.00669342162296594323)/(magic*root)*p))


def record(db, row):
    from app.services.app_gateway import public_record
    result = public_record(db, row)
    prefix = {'task': 'srv', 'snapshot': 'snap', 'feedback': 'fb', 'warning': 'warn'}[row.kind]
    result.update(id=f'{prefix}-{row.id}', clientId=row.external_id,
                  lane=lane(row.payload.get('lane')), receivedAt=milliseconds(row.created_at))
    if row.kind == 'task':
        for key in ('name', 'kind', 'mode', 'deviceResultNote', 'verifyNote', 'abnormalNote'):
            result.setdefault(key, None)
        for key in ('startedAt', 'finishedAt', 'targetM', 'traveledM'):
            result.setdefault(key, 0)
        result.setdefault('segments', [])
        result.setdefault('deviceResult', None)
        result.setdefault('verifyResult', None)
        result['eventNo'] = str(row.event_id) if row.event_id else None
    elif row.kind == 'snapshot':
        result.update(hasImage=bool(row.media_id), placeholder=False,
                      riskId=str(row.event_id) if row.event_id else None)
        for key in ('taskName', 'eventLabel', 'note'):
            result.setdefault(key, None)
        result.setdefault('capturedAt', 0)
    elif row.kind == 'warning':
        from app.models import Event
        event = db.get(Event, row.event_id) if row.event_id else None
        published = bool(event and event.event_status == 'active')
        result.update(publishedAt=milliseconds(event.updated_at) if published else 0,
                      channels=['nav_event'] if published else [],
                      status=event.event_status if event else 'pending', riskId=str(row.event_id) if row.event_id else None)
    return result


def get_record(db, user, kind, identifier):
    prefix = {'task': 'srv-', 'snapshot': 'snap-'}[kind]
    query = select(AppRecord).where(AppRecord.user_id == user.id, AppRecord.kind == kind)
    if identifier.startswith(prefix) and identifier[len(prefix):].isdigit() and len(identifier) < 30:
        number = int(identifier[len(prefix):])
        if not 0 < number <= 9223372036854775807:
            raise APIError(404, 'not_found', '记录不存在')
        query = query.where(AppRecord.id == number)
    else:
        query = query.where(AppRecord.external_id == identifier)
    row = db.scalar(query)
    if row is None:
        raise APIError(404, 'not_found', '记录不存在或不属于当前账号')
    return row


def records(db, user, kind, page=1, size=20, code=None, start=None, end=None, offset=None):
    query = select(AppRecord).where(AppRecord.user_id == user.id, AppRecord.kind == kind)
    if code:
        query = query.join(Device).where(Device.device_code == code)
    time_key = 'startedAt' if kind == 'task' else 'capturedAt'
    # Historical records may omit client times; created_at remains a valid fallback.
    text_time = AppRecord.payload[time_key].astext
    timestamp = case((text_time.op('~')('^[0-9]{1,15}$'), cast(text_time, BigInteger)),
                     else_=func.extract('epoch', AppRecord.created_at)*1000)
    if start is not None:
        query = query.where(timestamp >= start)
    if end is not None:
        query = query.where(timestamp <= end)
    if start is not None and end is not None and start > end:
        raise APIError(400, 'bad_request', 'from 不能晚于 to')
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(AppRecord.created_at.desc(), AppRecord.id.desc()).offset(
        (page-1)*size if offset is None else offset).limit(size))
    return dict(items=[record(db, row) for row in rows], page=page, size=size, total=total)
