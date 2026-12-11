"""Opt-in new demo records: authenticated HTTP/WS and independent PostgreSQL proof."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import json
from pathlib import Path
import re
import secrets
import sys
from simulate_cones import Demo,ROOT,login_admin,failure_message
from verify_runtime import check_health,local_origin,ProbeError,realtime_url


def verify_alarm(demo,row,kind):
    delivered=demo.wait(kind,lambda data:data.get('alarm',{}).get('id')==row['id'] and data['alarm']['revision']==row['revision'])['alarm']
    if delivered!=row: raise ValueError('Alarm REST/WS mismatch')
    values=demo.connection.execute(demo.text('SELECT status,revision,device_id FROM alarms WHERE id=:id'),{'id':row['id']}).one()
    if tuple(values)!=(row['status'],row['revision'],row['device_id']): raise ValueError('Alarm not committed independently')
    print('PASS: 告警 '+row['status']+'，REST / 认证 WebSocket / 独立数据库一致')


def main(argv=None):
    parser=argparse.ArgumentParser(description='阶段 8 认证告警闭环；仅创建新演示记录，保留历史供浏览器核验')
    parser.add_argument('--base-url',type=local_origin,default='http://127.0.0.1:8000')
    parser.add_argument('--prepare',action='store_true')
    parser.add_argument('--prefix',default='AlarmReview-'+secrets.token_hex(6))
    args=parser.parse_args(argv)
    if not args.prepare: parser.error('必须通过 --prepare 明确创建独立演示设备/事件/任务')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,44}',args.prefix): parser.error('prefix must be a non-secret code of at most 45 characters')
    stage='环境检查';demo=None
    try:
        if sys.version_info[:2]!=(3,11) or Path(sys.prefix).name!='riskplatform': raise ProbeError('请使用 Conda riskplatform / Python 3.11。')
        stage='后端健康检查';check_health(args.base_url)
        sys.path.insert(0,str(ROOT/'backend'))
        from app.db.session import get_engine
        from sqlalchemy import text
        from websockets.sync.client import connect
        with ExitStack() as stack:
            stage='数据库与迁移检查';connection=stack.enter_context(get_engine().connect())
            if connection.scalar(text('SELECT version_num FROM alembic_version'))!='0012_binding_secret':
                raise ProbeError('请先执行 python scripts/revalidate_phases.py，迁移须为 0012_binding_secret。')
            stage='管理员登录';login=login_admin(args.base_url)
            if login['user']['role']!='admin': raise ProbeError('演示准备需要已有管理员账号。')
            stage='WebSocket 认证'
            observer=stack.enter_context(connect(realtime_url(args.base_url),proxy=None,open_timeout=10))
            observer.send(json.dumps({'type':'authenticate','token':login['access_token']}))
            if json.loads(observer.recv(timeout=10)).get('type')!='ready': raise ValueError('Observer authentication failed')
            demo=Demo(args.base_url,connection,observer,text,login['access_token']);login=None
            demo.request('alarms?limit=1');demo.request('operation-logs?limit=1')
            # No credential rotation or edits to existing devices. Unique codes fail closed.
            device=demo.request('devices',{'device_code':args.prefix+'-Device','name':'阶段 8 告警验收设备','device_type':'triangle'})
            token=demo.request(f"devices/{device['id']}/token",{})['device_token']
            event=demo.request('events',{'event_code':args.prefix+'-Event','event_type':'road_maintenance','title':'阶段 8 告警闭环验收','longitude':116.4,'latitude':39.9})
            demo.request(f"events/{event['id']}/activate",{})
            task=demo.request('triangle-tasks',{'task_code':args.prefix+'-Task','device_id':device['id'],'event_id':event['id'],
                              'road_scene':'城市道路','traffic_direction':'东向','target_distance_m':50,'target_longitude':116.4005,'target_latitude':39.9})
            path=f"device-ingest/{device['device_code']}/status"
            def battery(value): demo.request(path,{'battery':value,'health_status':'normal','warning_state':'none'},token)
            def rows(): return demo.request(f"alarms?device_id={device['id']}&alarm_type=low_battery")
            battery(19);row=rows()[0];verify_alarm(demo,row,'alarm_created')
            battery(19)
            if len(rows())!=1: raise ValueError('Duplicate active alarm')
            row=demo.request(f"alarms/{row['id']}/acknowledge",{'expected_revision':row['revision'],'description':'演示：现场已知悉'})
            verify_alarm(demo,row,'alarm_updated')
            battery(22);row=rows()[0]
            if row['status']!='acknowledged': raise ValueError('Hysteresis recovered too early')
            # Consume the intermediate evidence notification, then verify recovery.
            verify_alarm(demo,row,'alarm_updated')
            battery(30);row=rows()[0]
            if row['status']!='resolved': raise ValueError('Fresh battery recovery did not resolve')
            verify_alarm(demo,row,'alarm_updated')
            row=demo.request(f"alarms/{row['id']}/close",{'expected_revision':row['revision']})
            verify_alarm(demo,row,'alarm_updated')
            report_path=f"device-ingest/{device['device_code']}/alarms"
            report={'sample_id':args.prefix+'-Sample','alarm_type':'sensor_error','active':True,
                    'observed_at':datetime.now(timezone.utc).isoformat(),'triangle_task_id':task['id']}
            sensor=demo.request(report_path,report,token);verify_alarm(demo,sensor,'alarm_created')
            retry=demo.request(report_path,report,token)
            if retry['id']!=sensor['id'] or retry['revision']!=sensor['revision']: raise ValueError('Report retry not idempotent')
            report.update(sample_id=args.prefix+'-Recovery',active=False,observed_at=datetime.now(timezone.utc).isoformat())
            sensor=demo.request(report_path,report,token);verify_alarm(demo,sensor,'alarm_updated')
            if sensor['status']!='resolved': raise ValueError('Explicit sensor recovery did not resolve')
            timeline=demo.request(f"events/{event['id']}/timeline?limit=200")
            if not {'event','triangle_task','alarm'}.issubset({item['type'] for item in timeline}): raise ValueError('Incomplete event timeline')
            if not demo.request(f"triangle-tasks/{task['id']}/history"): raise ValueError('Missing task history')
            if not demo.request(f"operation-logs?resource_type=alarm&resource_id={row['id']}"): raise ValueError('Missing alarm audit')
            if demo.request(f"events/{event['id']}")['event_status']!='active': raise ValueError('Alarm incorrectly changed road event')
            print('PASS: 去重、确认、回差恢复、关闭、设备报告重试、时间线和审计；道路事件保持独立')
            print('Phase 8 authenticated runtime: PASS')
            print('演示记录已保留，供浏览器检查；前缀：'+args.prefix)
            print('此结果不替代锥桶闭环及浏览器验收。')
        return 0
    except Exception as error:
        print(failure_message(error,demo.stage if demo else stage,demo.write_attempted if demo else False))
        return 1


if __name__=='__main__': raise SystemExit(main())
