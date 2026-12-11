"""Simulate local App control results and local trail following, not cloud planning.

Opt-in new demo hardware only. Verifies REST commits, authenticated WS messages
and a separate PostGIS connection. Does not send real chassis commands.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import errno
from getpass import getpass
import json
import math
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from verify_runtime import NoRedirect, ProbeError, check_health, local_origin, realtime_url

ROOT=Path(__file__).resolve().parents[1]
RADIUS=6371008.8


def local_http():
    # Never send login/device credentials through a proxy or an HTTP redirect.
    return build_opener(ProxyHandler({}), NoRedirect())


def login_admin(origin):
    username=input('Web administrator username: ').strip()
    password=getpass('Web administrator password (hidden): ')
    request=None
    try:
        request=Request(origin+'/api/v1/auth/login',
                        data=json.dumps({'username':username,'password':password}).encode(),
                        headers={'Content-Type':'application/json'},method='POST')
        with local_http().open(request,timeout=15) as response:
            return json.load(response)
    finally:
        password=None
        request=None


def transport_hint(error):
    """Classify transport errors without rendering URLs or exception values."""
    reason=error.reason if isinstance(error,URLError) else error
    code=getattr(reason,'errno',None)
    if isinstance(reason,ConnectionRefusedError) or code==errno.ECONNREFUSED:
        return '连接被拒绝；请启动后端并确认它正在监听所选端口（默认 127.0.0.1:8000）。'
    if isinstance(reason,TimeoutError) or code==errno.ETIMEDOUT:
        return '连接或响应超时；请检查后端终端是否仍在运行及其日志。'
    if isinstance(reason,ssl.SSLError):
        return 'HTTPS/TLS 连接失败；请核对所选服务的协议和证书。'
    if isinstance(reason,PermissionError) or code in {errno.EPERM,errno.EACCES}:
        return '当前执行环境不允许此连接；请在可访问本机服务的 riskplatform 终端执行。'
    if isinstance(reason,socket.gaierror):
        return '本机主机名解析失败；请使用 --base-url http://127.0.0.1:8000。'
    if isinstance(reason,ConnectionResetError) or code in {errno.ECONNRESET,errno.EPIPE}:
        return '连接中断；请检查后端是否退出或在模拟期间重启。'
    if code in {errno.EHOSTUNREACH,errno.ENETUNREACH}:
        return '本机服务地址不可达；请在启动后端的同一主机上运行模拟器。'
    return '连接失败；请检查本机后端、端口和协议。'


def failure_message(error,stage,write_attempted=False):
    if isinstance(error,HTTPError):
        hints={401:'账号密码或凭证无效。',403:'请检查管理员角色或设备权限。',
               404:'接口不存在；请确认后端已重启并加载当前阶段代码。',
               409:'状态、版本或设备占用冲突。',422:'请求字段校验失败。'}
        if 300<=error.code<400:
            hint='服务返回重定向，已停止；请核对本机端口上的服务。'
        elif error.code>=500:
            hint='后端返回服务错误；请检查后端终端日志。'
        else:
            hint=hints.get(error.code,'请检查服务配置和接口要求。')
        detail=f'HTTP {error.code}；{hint}'
    elif isinstance(error,(URLError,OSError)):
        detail=transport_hint(error)
    elif isinstance(error,ProbeError):
        # ProbeError is produced only by our fixed health/migration checks.
        detail=str(error)
    else:
        detail=f'{type(error).__name__}；请检查本机服务、迁移和演示流程。'
    records=('演示写入可能已提交，已有记录不自动删除；请使用新前缀重试。'
             if write_attempted else '尚未发送演示写入请求。')
    return f'模拟未完成（{stage}）：{detail} {records} 未输出密码或凭证。'


def request_stage(path,method):
    # Use fixed descriptions, never user-supplied URLs, codes or request bodies.
    if path.startswith('device-ingest/'):
        if path.endswith('/cone-operation-status'): return '作业成员状态同步'
        if path.endswith('/position'): return '设备位置同步'
        return '设备状态同步'
    if path.startswith('cone-operations/'):
        if path.endswith('/park-confirmation'): return '现场驻车确认'
        if path.endswith('/rejoin-confirmation'): return '现场重新入队确认'
        return '锥桶作业管理'
    if path.startswith('cone-operations'):
        return '阶段 7 API 检查' if method=='GET' else '演示作业创建'
    if path.startswith('devices'):
        if path.endswith('/token'): return '演示设备凭证创建'
        return '演示设备检查' if method=='GET' else '演示设备创建'
    if path.startswith('events'): return '演示道路事件同步'
    return '演示 API 请求'


def distance(a,b):
    lat1,lat2=map(math.radians,(a[1],b[1])); dlat=lat2-lat1; dlon=math.radians(b[0]-a[0])
    value=math.sin(dlat/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 2*RADIUS*math.asin(min(1,math.sqrt(max(0,value))))


def offset(origin,east,north):
    return (origin[0]+math.degrees(east/(RADIUS*math.cos(math.radians(origin[1])))),origin[1]+math.degrees(north/RADIUS))


def trail_lengths(points):
    lengths=[0.0]
    for a,b in zip(points,points[1:]): lengths.append(lengths[-1]+distance(a,b))
    return lengths


def trail_point(points,lengths,travelled):
    """A follower samples the already visited lead trail at its own progress."""
    if travelled<=0: return points[0]
    for index in range(1,len(points)):
        if lengths[index]>=travelled:
            span=lengths[index]-lengths[index-1]
            ratio=(travelled-lengths[index-1])/span if span else 0
            return tuple(a+(b-a)*ratio for a,b in zip(points[index-1],points[index]))
    return points[-1]


class Demo:
    def __init__(self,base,connection,observer,text,web_token):
        self.base=base; self.connection=connection; self.observer=observer; self.text=text; self.web_token=web_token
        self.op=None; self.hardware=[]; self.states=[]; self.position_count=0; self.confirmation_count=0
        self.pending_alarms=[]
        self.http=local_http()
        self.stage='阶段 7 API 检查'; self.write_attempted=False

    def request(self,path,data=None,token=None,method=None):
        method=method or ('POST' if data is not None else 'GET')
        self.stage=request_stage(path,method)
        request=Request(self.base+'/api/v1/'+path,data=json.dumps(data).encode() if data is not None else None,
                        headers={'Authorization':'Bearer '+(token or self.web_token),'Content-Type':'application/json'},
                        method=method)
        # A missing response cannot prove that a write did not commit.
        if method not in {'GET','HEAD'}: self.write_attempted=True
        with self.http.open(request,timeout=15) as response: return json.load(response)

    def wait(self,kind,predicate):
        self.stage='WebSocket 实时消息验证'
        # Alarm notifications may precede the operation notification for the
        # same commit. Preserve them while verifying the operation response.
        for index,message in enumerate(self.pending_alarms):
            if message['type']==kind and predicate(message['data']):
                return self.pending_alarms.pop(index)['data']
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            message=json.loads(self.observer.recv(timeout=max(.01,deadline-time.monotonic())))
            operation=message.get('data',{}).get('cone_operation',{})
            if self.op and operation.get('id')==self.op['id']:
                state=operation['operation_status']
                if not self.states or self.states[-1]!=state: self.states.append(state)
            if message.get('type')==kind and predicate(message.get('data',{})): return message['data']
            if message.get('type') in {'alarm_created','alarm_updated'}:
                self.pending_alarms.append(message)
                self.pending_alarms=self.pending_alarms[-256:]
        raise TimeoutError('No matching committed notification')

    def observed_operation(self,value):
        self.op=value
        delivered=self.wait('cone_operation_created' if value['revision']==1 else 'cone_operation_updated',
                            lambda data:data.get('cone_operation',{}).get('id')==value['id'] and data['cone_operation']['revision']==value['revision'])['cone_operation']
        if delivered!=value: raise ValueError('Operation WS/REST mismatch')
        self.stage='PostGIS 作业提交验证'
        row=self.connection.execute(self.text('SELECT operation_status,revision FROM cone_operations WHERE id=:id AND operation_code=:code'),{'id':value['id'],'code':value['operation_code']}).one()
        if tuple(row)!=(value['operation_status'],value['revision']): raise ValueError('Operation commit mismatch')
        return value

    def action(self,name):
        return self.observed_operation(self.request(f"cone-operations/{self.op['id']}/{name}",{'expected_revision':self.op['revision'],'local_result_confirmed':True}))

    def member(self,device):
        return next(row for row in self.op['members'] if row['device_id']==device['id'])

    def position(self,hardware,point,work,interval=1,previous=None):
        device,token=hardware
        speed=distance(previous,point)/interval if previous is not None else 0
        self.request(f"device-ingest/{device['device_code']}/status",{'work_status':work,'battery':85,'health_status':'normal','warning_state':'none'},token)
        sampled=datetime.now(timezone.utc).isoformat()
        value=self.request(f"device-ingest/{device['device_code']}/position",{'longitude':point[0],'latitude':point[1],'speed':speed,'heading':0.0,'position_accuracy':0.5,'recorded_at':sampled},token)
        if not value['current_position_updated']: raise ValueError('Current position was not advanced')
        payload=self.wait('device_position_updated',lambda data:data.get('position',{}).get('id')==value['position']['id'])
        coordinates=payload['current_status']['current_position']['coordinates']
        if any(abs(actual-expected)>1e-8 for actual,expected in zip(coordinates,point)): raise ValueError('Position WS mismatch')
        self.stage='PostGIS 位置提交验证'
        row=self.connection.execute(self.text('SELECT ST_X(position),ST_Y(position),ST_SRID(position) FROM device_positions WHERE id=:id AND device_id=:device'),{'id':value['position']['id'],'device':device['id']}).one()
        if tuple(row)!=(point[0],point[1],4326): raise ValueError('Committed position mismatch')
        self.position_count+=1
        return sampled

    def status(self,hardware,state,reason=None,sampled=None,actual_spacing=None):
        device,token=hardware; member=self.member(device)
        data={'operation_id':self.op['id'],'expected_revision':member['revision'],'device_operation_status':state,
              'sequence_no':member['sequence_no'],'communication_quality':0.95,'position_accuracy':0.5,'recorded_at':sampled or datetime.now(timezone.utc).isoformat()}
        if member['role']=='slave':
            data.update(follow_spacing_m=member['effective_follow_spacing_m'],follow_link_status='connected')
            if actual_spacing is not None: data['actual_follow_spacing_m']=actual_spacing
        else:
            data.update(control_mode='manual_app' if state in {'following','returning'} else 'idle',control_link_status='connected')
        if reason: data['failure_reason']=reason
        self.observed_operation(self.request(f"device-ingest/{device['device_code']}/cone-operation-status",data,token))

    def confirmation(self,hardware,action):
        device,token=hardware; member=self.member(device)
        path=f"cone-operations/{self.op['id']}/devices/{device['id']}/{action}-confirmation"
        value=self.request(path,{'expected_revision':member['revision'],'confirmation_id':action+'-'+secrets.token_hex(8),'local_result_confirmed':True},token)
        self.observed_operation(value)
        self.stage='PostGIS 驻车/入队证据验证'
        row=self.connection.execute(self.text('SELECT device_operation_status,ST_X(parked_position),ST_Y(parked_position),ST_SRID(parked_position),parked_at IS NOT NULL,rejoined_at IS NOT NULL FROM cone_operation_devices WHERE operation_id=:operation AND device_id=:device'),{'operation':self.op['id'],'device':device['id']}).one()
        expected=self.member(device)
        if row[0]!=expected['device_operation_status'] or tuple(row[1:4])!=(*expected['parked_position']['coordinates'],4326) or not row[4]:
            # Compare float coordinates with serialization tolerance below.
            if row[0]!=expected['device_operation_status'] or row[3]!=4326 or not row[4] or any(abs(a-b)>1e-8 for a,b in zip(row[1:3],expected['parked_position']['coordinates'])):
                raise ValueError('Parking/rejoin committed evidence mismatch')
        if action=='rejoin' and not row[5]: raise ValueError('Rejoin timestamp missing')
        self.confirmation_count+=1

    def verify_alarm(self,hardware,kind,state):
        device,_=hardware
        rows=self.request(f"alarms?device_id={device['id']}&alarm_type={kind}&limit=200")
        rows=[row for row in rows if row['cone_operation_id']==self.op['id']]
        if len(rows)!=1 or rows[0]['status']!=state: raise ValueError('Missing or incorrect cone alarm')
        row=rows[0]
        delivered=self.wait('alarm_created' if row['revision']==1 else 'alarm_updated',
                            lambda data:data.get('alarm',{}).get('id')==row['id'] and data['alarm']['revision']==row['revision'])['alarm']
        if delivered!=row: raise ValueError('Alarm REST/WS mismatch')
        self.stage='PostGIS 告警提交验证'
        committed=self.connection.execute(self.text('SELECT status,revision,device_id,cone_operation_id,event_id FROM alarms WHERE id=:id'),{'id':row['id']}).one()
        if tuple(committed)!=(state,row['revision'],device['id'],self.op['id'],self.op['event_id']):
            raise ValueError('Alarm independent database read mismatch')
        print(f'PASS: {kind} → {state}；REST / 认证 WS / 独立数据库一致')

    def close_event(self,event_id):
        """Only called for this run's new event, after proving task independence."""
        event=self.request(f'events/{event_id}')
        committed=self.connection.scalar(self.text('SELECT event_status FROM events WHERE id=:id'),{'id':event_id})
        if event['event_status']!='active' or committed!='active':
            raise ValueError('Task completion must leave the event active before explicit closure')
        for action,state in [('request-close','closing'),('close','closed')]:
            event=self.request(f'events/{event_id}/{action}',{'description':'最终演示：管理端显式关闭道路事件'})
            delivered=self.wait('event_status_changed',lambda data:data.get('event',{}).get('id')==event_id and data['event']['event_status']==state)['event']
            if event['event_status']!=state or delivered!=event: raise ValueError('Event closure REST/WS mismatch')
            committed=self.connection.execute(self.text('SELECT event_status,closed_at IS NOT NULL FROM events WHERE id=:id'),{'id':event_id}).one()
            if tuple(committed)!=(state,state=='closed'): raise ValueError('Event closure independent database read mismatch')
        actions=list(self.connection.scalars(self.text('SELECT action FROM event_history WHERE event_id=:id ORDER BY id'),{'id':event_id}))
        if actions!=['created','activate','request-close','close']: raise ValueError('Event closure history mismatch')
        print('PASS: 任务完成后事件仍 active；管理端显式 request-close → closing → close → closed，历史及认证 WS 一致。')

    def all_rows(self,path):
        rows=[]
        for offset_index in range(0,100001,200):
            page=self.request(f'{path}?limit=200&offset={offset_index}')
            rows.extend(page)
            if len(page)<200: return rows
        raise ValueError('Demo history exceeds verification limit')


def main(argv=None):
    parser=argparse.ArgumentParser(description='数学模拟现场 App 人工主控结果与本地主从跟随；不发送云端底盘指令')
    parser.add_argument('--base-url',type=local_origin,default='http://127.0.0.1:8000')
    parser.add_argument('--prepare',action='store_true',help='Explicitly create four new independent demo devices')
    parser.add_argument('--verify',action='store_true',help='Require actual PostGIS and authenticated WS verification')
    parser.add_argument('--close-event',action='store_true',help='After completion, explicitly close only the new demo event and verify its history/WS/database')
    parser.add_argument('--prefix',default='ConeDemo-'+secrets.token_hex(6))
    parser.add_argument('--steps',type=int,default=24)
    parser.add_argument('--interval',type=float,default=1)
    parser.add_argument('--longitude',type=float,default=116.4)
    parser.add_argument('--latitude',type=float,default=39.9)
    args=parser.parse_args(argv)
    if not args.prepare or not args.verify: parser.error('--prepare and --verify are both required; only new demo hardware is supported')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,49}',args.prefix): parser.error('prefix must be a non-secret device-code prefix of at most 50 characters')
    if not 12<=args.steps<=240 or not math.isfinite(args.interval) or not .1<=args.interval<=3: parser.error('steps 12..240; interval .1..3 seconds')
    if not math.isfinite(args.longitude) or not math.isfinite(args.latitude) or not -179<=args.longitude<=179 or not -80<=args.latitude<=80: parser.error('local mathematical demo requires finite longitude [-179,179] / latitude [-80,80]')
    stage='执行环境检查'; demo=None
    try:
        if sys.version_info[:2]!=(3,11) or Path(sys.prefix).name!='riskplatform':
            raise ProbeError('请先 conda activate riskplatform，使用 Python 3.11。')
        stage='后端健康检查'
        check_health(args.base_url)
        print(f'PASS: 后端健康检查通过（{args.base_url}）。')
        sys.path.insert(0,str(ROOT/'backend'))
        from app.db.session import get_engine
        from sqlalchemy import text
        from websockets.sync.client import connect
        with ExitStack() as stack:
            stage='PostgreSQL 连接检查'
            connection=stack.enter_context(get_engine().connect())
            stage='数据库迁移版本检查'
            if connection.scalar(text('SELECT version_num FROM alembic_version'))!='0012_binding_secret':
                raise ProbeError('迁移版本应为 0012_binding_secret；请先运行 python scripts/revalidate_phases.py。')
            stage='管理员登录'
            login=login_admin(args.base_url)
            if login['user']['role']!='admin': raise ProbeError('准备演示需要管理员账号；请用已有管理员登录。')
            stage='WebSocket 连接与认证'
            observer=stack.enter_context(connect(realtime_url(args.base_url),proxy=None,open_timeout=10))
            observer.send(json.dumps({'type':'authenticate','token':login['access_token']}))
            if json.loads(observer.recv(timeout=10)).get('type')!='ready': raise ValueError('Observer authentication failed')
            demo=Demo(args.base_url,connection,observer,text,login['access_token']); login=None
            demo.request('cone-operations?limit=1')  # Check the restarted API before creating any demo data.
            codes=[args.prefix+'-Master']+[args.prefix+f'-Slave-{index}' for index in range(1,4)]
            for offset_index in range(0,100001,200):
                page=demo.request(f'devices?limit=200&offset={offset_index}')
                if any(device['device_code'] in codes for device in page): raise ValueError('Demo device code already exists; existing credentials preserved')
                if len(page)<200: break
            for index,code in enumerate(codes):
                device=demo.request('devices',{'device_code':code,'name':'人工主控演示 · '+('主锥桶' if index==0 else f'从锥桶 {index}'),'device_type':'master_cone' if index==0 else 'slave_cone'})
                token=demo.request(f"devices/{device['id']}/token",{})['device_token']; demo.hardware.append((device,token))
            event=demo.request('events',{'event_code':args.prefix+'-Event','event_type':'road_maintenance','title':'人工主控与现场驻车演示','longitude':args.longitude,'latitude':args.latitude})
            demo.request(f"events/{event['id']}/activate",{})
            operation=demo.request('cone-operations',{'operation_code':args.prefix+'-Op','name':'人工主控 + 协同跟随演示','event_id':event['id'],'master_device_id':demo.hardware[0][0]['id'],'default_follow_spacing_m':1.5,'speed_limit_mps':0.5})
            demo.observed_operation(operation)
            for sequence,(device,_) in enumerate(demo.hardware[1:],1):
                demo.observed_operation(demo.request(f"cone-operations/{demo.op['id']}/devices",{'expected_revision':demo.op['revision'],'device_id':device['id'],'role':'slave','sequence_no':sequence}))
            origin=(args.longitude,args.latitude); spacing=1.5; step=.5*args.interval
            trail=[offset(origin,index*spacing,0) for index in range(-3,1)]; lengths=trail_lengths(trail)
            progress={index:lengths[-1]-spacing*index for index in range(1,4)}
            points={0:origin,**{index:trail_point(trail,lengths,progress[index]) for index in range(1,4)}}
            for index,hardware in enumerate(demo.hardware): demo.position(hardware,points[index],'standby')
            demo.action('start-grouping')
            for hardware in demo.hardware: demo.status(hardware,'assigned')
            demo.action('mark-ready'); demo.action('start')
            print('Demo operation:',demo.op['operation_code'],'; local-control results only; no motor commands.')
            parked=set(); lead_route=[origin]
            park_steps={math.ceil(args.steps*index/3):index for index in range(1,4)}
            east=north=0.0
            for frame in range(1,args.steps+1):
                angle=0.0 if frame<=args.steps//2 else math.radians(8)
                east+=step*math.cos(angle); north+=step*math.sin(angle)
                lead=offset(origin,east,north); lead_route.append(lead); trail.append(lead); lengths=trail_lengths(trail)
                previous=points[0]; points[0]=lead
                sampled=demo.position(demo.hardware[0],lead,'manual_control',args.interval,previous); demo.status(demo.hardware[0],'following',sampled=sampled)
                queue=[index for index in range(1,4) if index not in parked]
                for index in range(1,4):
                    previous=points[index]
                    if index not in parked:
                        rank=queue.index(index)+1; desired=max(0,lengths[-1]-spacing*rank)
                        progress[index]=min(desired,progress[index]+step)
                        points[index]=trail_point(trail,lengths,progress[index])
                    state='parked' if index in parked else 'following'
                    sampled=demo.position(demo.hardware[index],points[index],state,args.interval,previous)
                    predecessor=0 if index in parked or queue.index(index)==0 else queue[queue.index(index)-1]
                    measured=distance(points[index],points[predecessor]) if index not in parked else None
                    demo.status(demo.hardware[index],state,sampled=sampled,actual_spacing=measured)
                if frame in park_steps:
                    index=park_steps[frame]; demo.confirmation(demo.hardware[index],'park'); parked.add(index)
                    print(f'现场人工驻车确认：Slave-{index:02d}；其他从桶继续跟随。')
                print(f'人工主控轨迹：{frame}/{args.steps} 帧已提交与验证')
                time.sleep(args.interval)
            snapshots={index:demo.member(demo.hardware[index][0])['parked_position'] for index in range(1,4)}
            demo.status(demo.hardware[2],'tilted','数学模拟：现场报告 Slave-02 倾倒')
            demo.verify_alarm(demo.hardware[2],'cone_tilted','open')
            time.sleep(args.interval)
            demo.status(demo.hardware[2],'parked')
            demo.verify_alarm(demo.hardware[2],'cone_tilted','resolved')
            shifted=offset(points[2],3,0)
            demo.position(demo.hardware[2],shifted,'parked'); demo.status(demo.hardware[2],'displaced','数学模拟：现场报告 Slave-02 偏移')
            demo.verify_alarm(demo.hardware[2],'cone_displaced','open')
            time.sleep(args.interval)
            if demo.member(demo.hardware[2][0])['parked_position']!=snapshots[2]: raise ValueError('Displacement overwrote parking evidence')
            demo.position(demo.hardware[2],points[2],'parked'); demo.status(demo.hardware[2],'parked')
            demo.verify_alarm(demo.hardware[2],'cone_displaced','resolved')
            demo.observed_operation(demo.request(f"cone-operations/{demo.op['id']}",{'expected_revision':demo.op['revision'],'layout_label':'linear'},method='PATCH'))
            if demo.op['actual_geometry'] is None or demo.op['actual_geometry']['type']!='LineString': raise ValueError('Observed parking region missing')
            print('PASS: 人工驻车点来自实测位置；倾倒/偏移恢复保留原驻车证据；实际线形结果已形成。')
            deployed_geometry=demo.op['actual_geometry']
            demo.action('start-return')
            for index in range(1,4):
                demo.confirmation(demo.hardware[index],'rejoin'); demo.status(demo.hardware[index],'returning')
                print(f'现场重新入队确认：Slave-{index:02d}')
            demo.status(demo.hardware[0],'returning')
            def return_frame(lead,append=True):
                previous=points[0]; points[0]=lead
                if append: trail.append(lead)
                cumulative=trail_lengths(trail)
                sampled=demo.position(demo.hardware[0],lead,'returning',args.interval,previous); demo.status(demo.hardware[0],'returning',sampled=sampled)
                for index in range(1,4):
                    old=points[index]; desired=max(0,cumulative[-1]-spacing*index)
                    progress[index]=min(desired,progress[index]+step)
                    points[index]=trail_point(trail,cumulative,progress[index])
                    sampled=demo.position(demo.hardware[index],points[index],'returning',args.interval,old); demo.status(demo.hardware[index],'returning',sampled=sampled,actual_spacing=distance(points[index],points[index-1]))
                time.sleep(args.interval)
            # Represents the local operator leading the return along the same
            # visited road; each follower samples that historical trail.
            for lead in reversed(lead_route[:-1]): return_frame(lead)
            for _ in range(args.steps*2+20):
                cumulative=trail_lengths(trail)
                if all(progress[index]>=max(0,cumulative[-1]-spacing*index)-1e-6 for index in range(1,4)): break
                return_frame(points[0],append=False)
            else: raise ValueError('Local follow queue did not finish returning')
            for index,hardware in enumerate(demo.hardware):
                demo.position(hardware,points[index],'returned'); demo.status(hardware,'returned')
            demo.action('complete')
            if demo.states!=['created','grouping','ready','active','returning','completed']: raise ValueError('Operation lifecycle WS mismatch')
            if demo.op['actual_geometry']!=deployed_geometry: raise ValueError('Recovery changed deployment snapshot')
            if demo.request(f"events/{event['id']}")['event_status']!='active': raise ValueError('Cone completion changed road event')
            demo.stage='PostGIS 回收结果验证'
            rows=connection.execute(text('SELECT device_operation_status,operation_status,parked_at IS NOT NULL,rejoined_at IS NOT NULL,returned_at IS NOT NULL FROM cone_operation_devices WHERE operation_id=:id ORDER BY sequence_no'),{'id':demo.op['id']}).all()
            if len(rows)!=4 or any(row[0]!='returned' or row[1]!='completed' or not row[4] for row in rows) or any(not row[2] or not row[3] for row in rows[1:]): raise ValueError('Recovery evidence mismatch')
            if distance(points[0],origin)>0.01: raise ValueError('Lead did not return to origin')
            history=demo.all_rows(f"cone-operations/{demo.op['id']}/history")
            if sum(item['action']=='park-confirmed' for item in history)!=3 or sum(item['action']=='rejoin-confirmed' for item in history)!=3:
                raise ValueError('Parking/rejoining history mismatch')
            if not any(item['action']=='control_session_started' for item in history) or not any(item['action']=='control_session_ended' for item in history):
                raise ValueError('App control session history missing')
            track=demo.request(f"cone-operations/{demo.op['id']}/master-track?limit=1000")
            if len(track)<args.steps+1: raise ValueError('Master observed track missing')
            timeline=demo.all_rows(f"events/{event['id']}/timeline")
            if not {'event','cone_operation','cone_member','alarm'}<={item['type'] for item in timeline}: raise ValueError('Cone event timeline incomplete')
            if not demo.request(f"operation-logs?resource_type=cone_operation&resource_id={demo.op['id']}"):
                raise ValueError('Cone operation audit missing')
            print('PASS: 1 master + 3 slaves；created → grouping → ready → active → returning → completed；道路事件仍 active。')
            print(f'PASS: {demo.position_count} 个实际位置、{demo.confirmation_count} 次驻车/入队确认匹配认证 WS 与独立 PostGIS 查询。浏览器仍需观察。')
            if args.close_event: demo.close_event(event['id'])
            print('演示记录已保留，前缀：'+args.prefix+'；这是数学模拟，不是实际 App/设备性能验收。')
    except Exception as error:
        message=failure_message(error,demo.stage if demo is not None else stage,
                                demo.write_attempted if demo is not None else False)
        if isinstance(error,HTTPError): error.close()
        raise SystemExit(message) from None


if __name__=='__main__': main()
