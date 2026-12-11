"""Read current facts and persist deterministic alarms; never issue commands."""
import asyncio
from datetime import datetime,timezone
import logging
from sqlalchemy import select
from app.models import Device,DeviceStatus
from app.services.alarms import evaluate_device,queue_status
from app.services.audit import set_actor

logger=logging.getLogger(__name__)


def sweep(factory=None,batch_size=200,device_ids=None):
    if factory is None:
        from app.db.session import get_session_factory
        factory=get_session_factory()
    cursor=0;count=0
    while True:
        with factory() as db:
            set_actor(db,'system',None)
            query=select(Device).where(Device.id>cursor,Device.enabled.is_(True))
            if device_ids is not None: query=query.where(Device.id.in_(device_ids))
            devices=list(db.scalars(query.order_by(Device.id).limit(batch_size).with_for_update()))
            now=datetime.now(timezone.utc)
            for device in devices:
                status=db.get(DeviceStatus,device.id)
                previous=status.online_status if status is not None else None
                evaluate_device(db,device,status,now=now)
                if status is not None and status.online_status!=previous: queue_status(db,device,status)
            db.commit()
            count+=len(devices)
            if len(devices)<batch_size: return count
            cursor=devices[-1].id


async def run(stop):
    # Delayed first scan keeps /health independent of database availability.
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(),timeout=30)
            return
        except asyncio.TimeoutError:
            pass
        try:
            await asyncio.to_thread(sweep)
        except Exception as error:
            # Driver reprs and config strings can contain credentials.
            logger.warning('Alarm sweep failed (%s); check migration and database availability',type(error).__name__)
