"""Import all models so Alembic sees the complete core metadata."""

from app.models.core import Device, DevicePosition, DeviceStatus, Event, EventHistory, User

__all__ = ["User", "Device", "DeviceStatus", "DevicePosition", "Event", "EventHistory"]

from app.models.triangle import TriangleTask
__all__.append('TriangleTask')

from app.models.cones import ConeOperation, ConeOperationDevice, ConeOperationHistory
__all__.extend(['ConeOperation', 'ConeOperationDevice', 'ConeOperationHistory'])

from app.models.history import Alarm, OperationLog
__all__.extend(['Alarm', 'OperationLog'])

from app.models.bindings import DeviceBinding
__all__.append('DeviceBinding')
from app.models.gateway import AppRecord, AppSession, GatewayCommand, GatewayDevice, GatewayMedia, GatewayUpload
__all__.extend(['AppRecord', 'AppSession', 'GatewayCommand', 'GatewayDevice', 'GatewayMedia', 'GatewayUpload'])
from app.models.cooperation import CooperationPlan
__all__.append('CooperationPlan')
