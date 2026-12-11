from fastapi import APIRouter
from app.services.triangle_rules import ACTIVE
from app.api.dependencies import DB, IngestDevice, Reader, Writer
from app.api.routes import ID, PageSize, Offset
from app.models import TriangleTask
from app.schemas.triangle import TriangleCreate, TaskConfirmation
from app.services.triangle import create_task, get_task, public_task, public_task_row, task_projection, transition_task
from app.realtime.hub import hub
from app.services.app_access import app_scoped, bound_device_id
from app.services.notifications import notify_bound
from app.core.errors import APIError
router = APIRouter(prefix='/api/v1', tags=['triangle-tasks'])
def publish(db, task, kind='triangle_task_updated'):
    result = public_task(db, task)
    hub.publish(kind, {'triangle_task': result})
    notify_bound(db, kind, {'triangle_task': result}, device_id=task.device_id)
    return result
@router.get('/triangle-tasks')
def tasks(user: Reader, db: DB, limit: PageSize = 50, offset: Offset = 0):
    query = task_projection()
    if app_scoped(db): query = query.where(TriangleTask.device_id == bound_device_id(db))
    return [public_task_row(row) for row in db.execute(query.order_by(TriangleTask.created_at.desc(), TriangleTask.id.desc()).limit(limit).offset(offset))]
@router.post('/triangle-tasks', status_code=201)
def create(data: TriangleCreate, user: Writer, db: DB):
    device_id = bound_device_id(db, lock=True, expected_type='triangle')
    if device_id is not None:
        if data.device_id is not None and data.device_id != device_id:
            raise APIError(403, 'DEVICE_NOT_BOUND_TO_USER', '不能为其他设备创建任务')
        data = data.model_copy(update={'device_id': device_id})
    elif data.device_id is None:
        raise APIError(422, 'DEVICE_ID_REQUIRED', 'Web 管理创建任务需要选择设备')
    return publish(db, create_task(db, data), 'triangle_task_created')
@router.get('/triangle-tasks/{task_id}')
def detail(task_id: ID, user: Reader, db: DB):
    return public_task(db, get_task(db, task_id))
@router.post('/triangle-tasks/{task_id}/start')
def start(task_id: ID, user: Writer, db: DB):
    return publish(db, transition_task(db, task_id, 'start'))
@router.post('/triangle-tasks/{task_id}/request-return')
def request_return(task_id: ID, user: Writer, db: DB):
    return publish(db, transition_task(db, task_id, 'request-return'))
@router.post('/triangle-tasks/{task_id}/abort')
def abort(task_id: ID, user: Writer, db: DB):
    return publish(db, transition_task(db, task_id, 'abort'))
@router.post('/device-ingest/{device_code}/triangle-tasks/{task_id}/confirm')
def confirm(task_id: ID, data: TaskConfirmation, device: IngestDevice, db: DB):
    task, changed = transition_task(db, task_id, data.state, device=device, confirmation=data)
    return publish(db, task) if changed else public_task(db, task)
@router.get('/device-ingest/{device_code}/triangle-tasks')
def device_tasks(device: IngestDevice, db: DB, limit: PageSize = 50, offset: Offset = 0, active_only: bool = False):
    query = task_projection().where(TriangleTask.device_id == device.id)
    if active_only: query = query.where(TriangleTask.task_status.in_(ACTIVE))
    return [public_task_row(row) for row in db.execute(query.order_by(TriangleTask.id.desc()).limit(limit).offset(offset))]
