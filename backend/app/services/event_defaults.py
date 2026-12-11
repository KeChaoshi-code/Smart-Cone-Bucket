"""Defaults shared by event requests and persistence; no database or network IO."""
from datetime import datetime, timezone
from uuid import uuid4

EVENT_NAMES = {
    'vehicle_breakdown': '车辆故障', 'traffic_accident': '交通事故',
    'road_maintenance': '道路养护', 'facility_repair': '设施抢修',
    'temporary_construction': '临时施工', 'other': '其他事件',
}


def new_event_code() -> str:
    return f"EVT-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid4().hex[:16].upper()}"


def event_summary(event_type: str, road_name: str | None) -> str:
    kind = EVENT_NAMES.get(event_type, '道路事件')
    road = (road_name or '').strip()
    return f'{kind} · {road}'[:200] if road else kind
