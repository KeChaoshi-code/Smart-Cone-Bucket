"""Pure deterministic observation rules. Unknown measurements never prove recovery."""
from dataclasses import dataclass
from datetime import datetime,timedelta,timezone
import math
from app.core.config import _file_setting
import os

TITLES={'device_offline':'设备离线','low_battery':'设备低电量','position_abnormal':'定位异常',
        'communication_error':'设备通信异常','sensor_error':'传感器异常','triangle_task_failed':'三角牌任务失败',
        'triangle_out_of_area':'三角牌越界','triangle_return_failed':'三角牌回收失败',
        'master_cone_offline':'主锥桶离线','slave_cone_offline':'从锥桶离线',
        'cone_tilted':'锥桶倾倒','cone_displaced':'锥桶偏移','master_control_link_lost':'现场主控链路丢失',
        'slave_follow_lost':'从锥桶跟随丢失','follow_distance_abnormal':'实际跟随间距异常','cone_rejoin_failed':'从锥桶重新入队失败'}


@dataclass(frozen=True)
class Policy:
    offline_seconds: float = 120
    battery_low: float = 20
    battery_recovery: float = 25
    accuracy_limit_m: float = 10
    follow_tolerance_m: float = 1
    version: str = 'phase8-v1'


def policy():
    values={}
    for name,field,default in [('ALARM_BATTERY_RECOVERY','battery_recovery',25),
                               ('ALARM_POSITION_ACCURACY_M','accuracy_limit_m',10),
                               ('ALARM_FOLLOW_TOLERANCE_M','follow_tolerance_m',1)]:
        raw=os.environ[name] if name in os.environ else _file_setting(name)
        try: value=float(raw) if raw else default
        except ValueError: raise ValueError('Invalid alarm rule configuration') from None
        if not math.isfinite(value) or value<=0: raise ValueError('Invalid alarm rule configuration')
        values[field]=value
    if not 20<=values['battery_recovery']<=100: raise ValueError('Invalid battery recovery threshold')
    return Policy(**values)


@dataclass(frozen=True)
class Observation:
    alarm_type: str
    active: bool | None
    source: str
    observed_at: datetime
    evidence: dict


def fresh(sampled,now,seconds=120):
    return sampled is not None and -300<=(now-sampled).total_seconds()<=seconds


def observations(device,status,member=None,task=None,*,now=None,settings=None):
    now=now or datetime.now(timezone.utc); settings=settings or Policy()
    result=[]
    def add(kind,active,source,observed=None,**evidence):
        result.append(Observation(kind,active,source,observed or now,{'rule_version':settings.version,**evidence}))
    if status is not None:
        offline_type={'master_cone':'master_cone_offline','slave_cone':'slave_cone_offline'}.get(device.device_type,'device_offline')
        heartbeat=status.last_heartbeat_at
        stale=heartbeat is not None and now-heartbeat>timedelta(seconds=settings.offline_seconds)
        add(offline_type,stale if heartbeat else None,'heartbeat',threshold=settings.offline_seconds,
            last_heartbeat_at=heartbeat.isoformat() if heartbeat else None)
        battery=status.battery if fresh(heartbeat,now) else None
        low=None if battery is None or settings.battery_low<=battery<settings.battery_recovery else battery<settings.battery_low
        add('low_battery',low,'battery',measured_value=battery,threshold=settings.battery_low,recovery_threshold=settings.battery_recovery,unit='%')
        recorded=status.position_recorded_at
        accuracy=status.position_accuracy
        abnormal=None if recorded is None else (not fresh(recorded,now) or (accuracy is not None and accuracy>settings.accuracy_limit_m))
        if recorded and fresh(recorded,now) and accuracy is None: abnormal=None
        add('position_abnormal',abnormal,'position',threshold=settings.accuracy_limit_m,measured_value=accuracy,unit='m')
        for kind in ['communication_error','sensor_error','cone_tilted','cone_displaced','master_control_link_lost','slave_follow_lost']:
            if (kind.startswith('cone_') and device.device_type=='triangle') or (kind=='master_control_link_lost' and device.device_type!='master_cone') or (kind=='slave_follow_lost' and device.device_type!='slave_cone'): continue
            reported=kind in {status.warning_state,status.health_status}
            # A single warning string cannot clear independently reported alarms.
            if reported and fresh(heartbeat,now): add(kind,True,'status-warning')
            elif status.warning_state=='none' and status.health_status=='normal' and fresh(heartbeat,now): add(kind,False,'status-warning')
    if member is not None:
        valid=fresh(member.report_recorded_at,now) and fresh(member.report_received_at,now)
        for state,kind in [('tilted','cone_tilted'),('displaced','cone_displaced'),('follow_lost','slave_follow_lost')]:
            if kind=='slave_follow_lost' and member.role!='slave': continue
            add(kind,(member.device_operation_status==state) if valid else None,'member',member.report_recorded_at,
                member_state=member.device_operation_status)
        if member.role=='master':
            value=getattr(member,'control_link_status',None)
            add('master_control_link_lost',(value=='lost') if valid and value in {'lost','connected'} else None,'control-link',member.report_recorded_at)
        else:
            link=getattr(member,'follow_link_status',None)
            add('slave_follow_lost',(link=='lost') if valid and link in {'lost','connected'} else None,'follow-link',member.report_recorded_at)
            measured=getattr(member,'actual_follow_spacing_m',None)
            expected=getattr(member,'effective_follow_spacing_m',None)
            difference=abs(measured-expected) if measured is not None and expected is not None else None
            add('follow_distance_abnormal',(difference>settings.follow_tolerance_m) if valid and difference is not None else None,
                'spacing',member.report_recorded_at,measured_value=measured,expected_spacing_m=expected,
                threshold=settings.follow_tolerance_m,unit='m')
    if task is not None and task.task_status=='failed':
        add('triangle_task_failed',True,'task',getattr(task,'completed_at',None),task_status=task.task_status)
        if getattr(task,'return_requested_at',None) is not None:
            add('triangle_return_failed',True,'task',getattr(task,'completed_at',None),task_status=task.task_status)
    return result
